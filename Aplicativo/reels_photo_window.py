"""Aba "Editar foto": filtros, ajustes, corte, fundo, texto e IA local.

As contas ficam em ``reels_photo_edit`` e a IA em ``reels_photo_ai``. A foto original nunca é alterada:
o resultado sai como cópia em ``Fotos/Editadas``.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
import math
import subprocess
import time
import tkinter as tk
from tkinter import colorchooser, filedialog, messagebox, ttk
import traceback

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps, ImageStat, ImageTk

import reels_photo_auto as auto
import reels_photo_edit as engine
from reels_photo_ai import Helper, PhotoAIError, free_memory
from reels_photo_drafts import Drafts
from reels_photo_edit import FILTERS, FONTS, HUES, Background, Border, Edits, Light, Text
from reels_formats import POSTS, titles
from reels_photos import PHOTO_SUFFIXES, read_photo
from reels_stickers import EMOJIS, KINDS, MAX_STICKERS, Sticker, box_of, drawn, missing, picture_ok, touched
import reels_keys
from reels_modes import Modes
import reels_places
import reels_prefs
import reels_sheet
import reels_theme as theme
import reels_tiles
from reels_layers import Layers

PHOTO_TYPES = [("Fotos", tuple(f"*{suffix}" for suffix in sorted({*PHOTO_SUFFIXES, ".psd"}))), ("Todos os arquivos", "*.*")]
PREVIEW_EDGE = 1300
UNDO_BYTES = 350_000_000  # fotos guardadas para o Desfazer
CUTOUT_NEEDS = 2.2  # GB livres para a IA recortar sem travar o PC
TABS = {"ia": ("magic", "Melhorar", "Melhorar a foto", "A IA arruma a foto sozinha."),
        "cortar": ("crop", "Cortar", "Cortar e girar", "Onde vai postar, tamanho e girar."),
        "ajustes": ("light", "Ajustes", "Luz e cor", "Clareie, escureça e mude as cores."),
        "fundo": ("person", "Fundo", "Fundo", "Tire, desfoque ou troque o fundo."),
        "texto": ("letters", "Texto", "Texto", "Escreva e arraste o texto em cima da foto."),
        "figuras": ("sticker", "Figurinhas", "Figurinhas", "Emoji, seta, sua logo ou esconder um rosto."),
        "retocar": ("eraser", "Retoque", "Retoque", "Apague mancha, espinha ou sujeira."),
        "moldura": ("grid", "Molduras", "Molduras", "Borda em volta ou várias fotos juntas."),
        "camadas": ("layers", "Camadas", "Camadas", "Tudo o que está em cima da foto, na ordem.")}
ON_FIGURES = ("figuras", "camadas")  # abas em que a figura escolhida se mexe na foto
# Os nomes e a ordem dos outros editores (Lightroom, CapCut); a frase aparece ao passar o mouse.
SLIDERS = {
    "Luz": (("brightness", "Brilho", -100, "Clareia ou escurece a foto."), ("contrast", "Contraste", -100, "Diferença entre o claro e o escuro."),
            ("exposure", "Exposição", -100, "Mais ou menos luz na foto toda, como na câmera."),
            ("highlights", "Realces", -100, "Só as partes claras, como o céu."), ("shadows", "Sombras", -100, "Só as partes escuras.")),
    "Cor": (("saturation", "Saturação", -100, "Deixa as cores mais fortes ou mais fracas."),
            ("warmth", "Temperatura", -100, "Para a esquerda, mais azul. Para a direita, mais amarelo."),
            ("tint", "Matiz", -100, "Para a esquerda, mais verde. Para a direita, mais rosa.")),
    "Efeitos": (("clarity", "Claridade", 0, "Destaca as formas e os detalhes."), ("haze", "Desembaçar", 0, "Tira a névoa da foto."),
                ("vignette", "Vinheta", 0, "Escurece os cantos."), ("fade", "Desbotar", 0, "Cara de foto antiga."),
                ("grain", "Granulado", 0, "Pontinhos de filme.")),
    "Detalhe": (("sharpness", "Nitidez", 0, "Deixa a foto menos borrada."), ("noise", "Reduzir ruído", 0, "Tira os pontinhos de foto escura."),
                ("skin", "Suavizar a pele", 0, "Deixa a pele mais lisa."))}
PLACES = {"tudo": "Tudo", "pessoa": "Só pessoa", "fundo": "Só fundo"}
CLOSEST = 8  # quantas vezes a vista aproxima
PLAIN = dict(ratio="original", zoom=0, turns=0, flip=False, angle=0.0, lean=0, side=0)
RATIO_NAMES = {"original": "Original", "9:16": "9:16", "4:5": "4:5", "1:1": "1:1", "16:9": "16:9"}
POST_HINT = "Escolha a rede"
POST_FREE = "Sem formato (tamanho original)"
BACKGROUNDS = {"": "Original", "desfocar": "Desfocado", "cor": "Cor", "foto": "Outra foto", "transparente": "Sem fundo"}
LOOKS = {"contorno": "Contorno", "caixa": "Caixa", "simples": "Simples"}
COLORS = ("#ffffff", "#111111", "#ffd43b", "#ff4d4d", "#ff7ac8", "#4dabf7", "#51cf66")
START = "Escolha uma foto para começar. A original nunca é alterada."


@dataclass(frozen=True, eq=False)
class State:
    """Tudo o que Desfazer precisa devolver. As imagens são guardadas por referência, sem cópia."""
    base: Image.Image
    edits: Edits = Edits()
    text: Text = Text()
    background: Background = Background()
    cut: Image.Image | None = None
    doubts: Image.Image | None = None
    plan: auto.Plan | None = None  # o que a IA sugeriu para esta foto
    style: str = "natural"
    power: int = 100
    stickers: tuple[Sticker, ...] = ()
    border: Border = Border()


def shrink(image: Image.Image, edge: int = PREVIEW_EDGE) -> Image.Image:
    small = image.copy()
    small.thumbnail((edge, edge), Image.Resampling.LANCZOS)
    return small


def read_with_alpha(path: Path) -> tuple[Image.Image, Image.Image | None]:
    """A foto e, se ela já vier sem fundo (PNG), o recorte."""
    photo = read_photo(path)
    if path.suffix.casefold() in {".png", ".webp"}:
        with Image.open(path) as original:
            if "A" in original.getbands() or "transparency" in original.info:
                clear = ImageOps.exif_transpose(original).convert("RGBA").resize(photo.size, Image.Resampling.LANCZOS)
                if clear.getchannel("A").getextrema()[0] < 250:
                    return clear.convert("RGB"), clear
    return photo, None


def touch(base: Image.Image, cut: Image.Image, where: Image.Image, back: bool) -> Image.Image:
    """Devolve (back) ou apaga a área clara de `where` no recorte."""
    if back:
        whole = base.convert("RGBA")
        made = cut.copy()
        made.paste(whole, mask=where)
        made.putalpha(ImageChops.lighter(cut.getchannel("A"), where))
        return made
    made = cut.copy()
    made.putalpha(ImageChops.subtract(cut.getchannel("A"), where))
    return made


def same_color(image: Image.Image, spot: tuple[int, int], reach: int) -> np.ndarray:
    """Área ligada ao ponto com cor parecida com a dele. Anda por linhas e colunas inteiras: bem mais rápido que ponto a ponto."""
    pixels = np.asarray(image, dtype=np.int16)
    alike = np.abs(pixels - pixels[spot[1], spot[0]]).sum(-1) <= reach
    runs = []
    for part in (alike, alike.T):
        change = np.ones(part.shape, dtype=bool)
        change[:, 1:] = part[:, 1:] != part[:, :-1]
        runs.append(np.cumsum(change.ravel()) - 1)
    found = np.zeros(alike.shape, dtype=bool)
    found[spot[1], spot[0]] = True
    amount = 0
    for _ in range(400):
        across = np.bincount(runs[0], weights=found.ravel()) > 0
        found = across[runs[0]].reshape(alike.shape) & alike
        down = np.bincount(runs[1], weights=found.T.ravel()) > 0
        found = down[runs[1]].reshape(alike.T.shape).T & alike
        if int(found.sum()) == amount:
            break
        amount = int(found.sum())
    return found


def patch_cut(cut: Image.Image, base: Image.Image, where: Image.Image) -> Image.Image:
    """Leva para o recorte uma mudança feita na foto, só na área clara de `where`."""
    made = cut.copy()
    made.paste(base.convert("RGBA"), mask=where)
    made.putalpha(cut.getchannel("A"))
    return made


class PhotoPage(Layers, Modes):
    first_tab = "ia"

    def __init__(self, studio, page: tk.Frame):
        self.studio, self.window = studio, page
        self.source: Path | None = None
        self.back: int | None = None  # posição da foto na lista do Reel, quando veio de lá
        self.state: State | None = None
        self.past: list[State] = []
        self.future: list[State] = []
        self.last_change = ("", 0.0)
        self.saved: Path | None = None
        self.dirty = self.loading = self.comparing = self.low = False
        self.job: str | None = None
        self.helper: Helper | None = None
        self.events: Queue = Queue()
        self.cache: dict = {}
        self.pictures: dict[Path, Image.Image] = {}
        self.pending = self.strip_pending = self.last_look = None
        self.stroke: dict | None = None
        self.drag = None
        self.picked = -1  # ponto de luz escolhido
        self.figure = -1  # figurinha escolhida
        self.last_edits: Edits | None = None  # da última foto salva, para repetir em outra
        self.divide = .5  # onde fica a linha de antes e depois
        self.joined: list[Path] = []  # fotos da última montagem ou arte
        self.design_memory: dict | None = None  # para reabrir a última arte e trocar textos
        self.drafts = Drafts(studio.root)
        self.draft: str | None = None  # onde esta edição está guardada
        self.draft_due = self.draft_thread = None
        self.send_next: str | None = None  # edição aberta pela tela inicial só para mandar
        self.show_sent = True
        self.draft_ok = True
        self.shown_box = (0, 0, 1, 1)  # onde a foto está na tela (maior que a tela quando a vista aproxima)
        self.wand_at: tuple[int, int] | None = None  # onde o mouse está com a Varinha
        self.wand_due = self.wand_photo = None
        self.near, self.aim = 1.0, (.5, .5)  # vista: quanto aproxima e que ponto fica no meio
        self.sharp = self.sharp_due = self.sharp_thread = None  # a foto em tamanho grande, para ver de perto
        self.controls: list = []
        self.draw()
        self.sync()
        self.poll()

    # -- montagem da tela ----------------------------------------------------
    def draw(self) -> None:
        studio, px, window = self.studio, self.studio.px, self.window
        top = tk.Frame(window, bg=theme.BG)
        top.pack(side="top", fill="x", padx=px(16), pady=(px(12), px(8)))
        self.open_button = studio.button(top, "Escolher foto", self.pick, style="Bg.TButton")
        self.open_button.pack(side="right")
        self.link_button = studio.button(top, "Colar link", self.paste_link, style="Bg.Ghost.TButton")
        self.link_button.pack(side="right", padx=(0, px(8)))
        theme.tooltip(self.link_button, "Copie o link de uma foto do Instagram ou do Pinterest e clique aqui.")
        self.models_button = studio.button(top, "Modelos", self.models_menu, style="Bg.Ghost.TButton")
        self.models_button.pack(side="right", padx=(0, px(8)))
        theme.tooltip(self.models_button, "Põe cores, texto e borda prontos com um clique. Você também guarda os seus.")
        self.resume_button = studio.button(top, "Continuar…", self.resume_menu, style="Bg.Ghost.TButton")
        theme.tooltip(self.resume_button, "Volta a uma foto que você já estava editando.")
        studio.label(top, "Editar foto", size=16, bg=theme.BG, bold=True).pack(side="left")
        self.name_text = tk.StringVar(master=window, value="A foto original nunca é alterada.")
        studio.flow(top, variable=self.name_text, bg=theme.BG).pack(side="left", fill="x", expand=True, padx=px(12))

        foot = tk.Frame(window, bg=theme.BG)
        foot.pack(side="bottom", fill="x", padx=px(16), pady=(px(4), px(12)))
        self.status = tk.StringVar(master=window, value=START)
        self.status_label = studio.flow(foot, variable=self.status, color=theme.TEXT, bg=theme.BG, bold=True)
        self.status_label.pack(fill="x")
        self.progress = ttk.Progressbar(foot, mode="determinate", style="Horizontal.TProgressbar", maximum=100)
        actions = self.actions = tk.Frame(foot, bg=theme.BG)
        actions.pack(fill="x", pady=(px(8), 0))
        self.undo_button = studio.button(actions, "Desfazer", self.undo, style="Bg.Ghost.TButton")
        self.redo_button = studio.button(actions, "Refazer", self.redo, style="Bg.Ghost.TButton")
        self.compare_button = studio.button(actions, "Antes e depois", self.compare, style="Bg.Ghost.TButton")
        theme.tooltip(self.compare_button, "Compara a foto original com a editada. Arraste a linha.")
        self.reset_button = studio.button(actions, "Voltar ao original", self.reset, style="Bg.Ghost.TButton")
        for button in (self.undo_button, self.redo_button, self.compare_button, self.reset_button):
            button.pack(side="left", padx=(0, px(6)))
        self.save_button = studio.button(actions, "Salvar foto", self.save, style="Bg.Primary.TButton")
        self.send_button = studio.button(actions, "Mandar", self.send, style="Bg.TButton")
        theme.tooltip(self.send_button, "Cria um arquivo .psd para outra pessoa continuar editando, aqui ou no Photoshop, Photopea e outros.")
        self.use_button = studio.button(actions, "Usar no meu Reel", self.use, style="Bg.Primary.TButton")
        self.folder_button = studio.button(actions, "Abrir pasta", self.open_folder, style="Bg.TButton")
        self.cancel_button = studio.button(actions, "Cancelar", self.cancel, style="Bg.TButton")

        body = tk.Frame(window, bg=theme.BG)
        body.pack(fill="both", expand=True, padx=px(16))
        side = tk.Frame(body, bg=theme.BG, width=px(376))
        side.pack(side="right", fill="y", padx=(px(12), 0))
        side.pack_propagate(False)
        self.tab = tk.StringVar(master=window, value=self.first_tab)
        self.scroll = theme.ScrollPage(side)
        self.panels = self.draw_rail(side, self.scroll.inner, TABS)
        self.scroll.pack(side="left", fill="both", expand=True)
        where = tk.Frame(self.panels["cortar"], bg=theme.BG)
        where.pack(fill="x", pady=(px(6), px(8)))
        studio.label(where, "Onde vai postar", bg=theme.BG, bold=True).pack(fill="x", pady=(0, px(4)))
        self.post = tk.StringVar(master=window, value=POST_HINT)
        self.post_box = ttk.Combobox(where, textvariable=self.post, values=(POST_FREE, *titles("f")), state="readonly", height=20,
                                     font=theme.BODY)
        self.post_box.pack(fill="x")
        self.post_box.bind("<<ComboboxSelected>>", self.pick_post)
        self.post_text = tk.StringVar(master=window)
        studio.flow(where, variable=self.post_text, bg=theme.BG).pack(fill="x", pady=(px(3), 0))
        self.draw_ai(self.panels["ia"])
        self.draw_adjust(self.panels["ajustes"])
        self.draw_crop(self.panels["cortar"])
        self.draw_retouch(self.panels["retocar"])
        self.draw_background(self.panels["fundo"])
        self.draw_text(self.panels["texto"])
        self.draw_figures(self.panels["figuras"])
        self.draw_layers(self.panels["camadas"])
        self.draw_border(self.panels["moldura"])

        editor = tk.Frame(body, bg=theme.BG)
        editor.pack(side="left", fill="both", expand=True)
        self.strip = tk.Canvas(editor, height=px(98), bg=theme.BG, highlightthickness=0, cursor="hand2")
        self.strip_bar = ttk.Scrollbar(editor, orient="horizontal", command=self.strip.xview)
        self.strip.configure(xscrollcommand=self.strip_bar.set)
        self.strip_bar.pack(side="bottom", fill="x")
        self.strip.pack(side="bottom", fill="x", pady=(px(8), px(2)))
        self.strip.bind("<Button-1>", self.click_strip)
        self.strip.bind("<MouseWheel>", lambda event: (self.strip.xview_scroll(-event.delta // 60, "units"), "break")[1])
        self.strip.bind("<<ReelsTheme>>", lambda _event: (self.strip.configure(bg=theme.BG), self.draw_strip()))
        self.window.bind("<Configure>", self.resized, add="+")
        self.view = tk.Canvas(editor, bg="black", highlightthickness=0, width=px(300), height=px(200))
        self.view.pack(fill="both", expand=True)
        self.view.bind("<Configure>", lambda _event: self.request())
        self.view.bind("<Button-1>", self.press)
        self.view.bind("<B1-Motion>", self.move)
        self.view.bind("<ButtonRelease-1>", self.release_mouse)
        self.view.bind("<MouseWheel>", self.wheel)
        self.view.bind("<Motion>", self.hover)
        for number in (2, 3):  # botão do meio ou direito: anda pela foto em qualquer aba
            self.view.bind(f"<Button-{number}>", self.grab)
            self.view.bind(f"<B{number}-Motion>", self.move)
            self.view.bind(f"<ButtonRelease-{number}>", self.release_mouse)
        self.lens = tk.Frame(self.view, bg="#1c1c20")
        self.near_text = tk.StringVar(master=self.window, value="100%")
        for text, action, tip in (("−", lambda: self.closer(1 / 1.5), "Afastar"), (None, lambda: self.closer(0), "Ver a foto inteira"),
                                  ("+", lambda: self.closer(1.5), "Ver de perto. A roda do mouse também aproxima.")):
            label = tk.Label(self.lens, text=text or "", bg="#1c1c20", fg="white", font=theme.BODY if text is None else theme.BOLD,
                             cursor="hand2", padx=px(9), pady=px(3))
            if text is None:
                label.configure(textvariable=self.near_text, width=5, padx=0)
            label.pack(side="left")
            label.bind("<Button-1>", lambda _event, action=action: action())
            theme.tooltip(label, tip)
        self.view.bind("<Delete>", lambda _event: self.drop_figure())
        self.view.bind("<Leave>", lambda _event: self.leave())
        self.keys = reels_keys.Keys(self.studio.window, self.studio.root, "foto", {
            "desfazer": self.undo, "refazer": self.redo, "salvar": self.save, "colar": self.paste}, self.shortcut)
        self.show_tab()

    def heading(self, parent, text: str, first: bool = False) -> None:
        self.heading_last = self.studio.label(parent, text, bg=theme.BG, bold=True)
        self.heading_last.pack(fill="x", pady=(0 if first else self.studio.px(12), self.studio.px(4)))

    def button(self, parent, text: str, action, *, style="Bg.TButton", tip: str = ""):
        made = self.studio.button(parent, text, action, style=style)
        self.controls.append(made)
        if tip:
            theme.tooltip(made, tip)
        return made

    def tools(self, parent, items, columns: int = 3, **pack) -> list:
        """Ações com desenho, lado a lado: (texto, ação[, dica])."""
        box = tk.Frame(parent, bg=theme.BG)
        box.pack(fill="x", **pack)
        made = reels_tiles.tools(box, items, columns)
        self.controls.extend(made)
        return made

    def segment(self, parent, options: dict, variable, action, columns: int = 0) -> None:
        box = tk.Frame(parent, bg=theme.BG)
        box.pack(fill="x")
        self.controls.extend(reels_tiles.choices(box, [(name, value) for value, name in options.items()], variable, action))

    def slider(self, parent, name: str, low: int, high: int, action, *, unit: str = "", tip: str = ""):
        """Controle deslizante com o valor ao lado; duplo clique volta ao começo."""
        px = self.studio.px
        head = tk.Frame(parent, bg=theme.BG)
        head.pack(fill="x", pady=(px(6), 0))
        called = self.studio.label(head, name, bg=theme.BG)
        called.pack(side="left")
        if tip:
            theme.tooltip(called, tip)
        shown = tk.StringVar(master=self.window, value="0")
        self.studio.label(head, variable=shown, color=theme.MUTED, bg=theme.BG).pack(side="right")

        def changed(value) -> None:
            number = round(float(value))
            shown.set(f"{number}{unit}")
            if not self.loading:
                action(number)

        made = ttk.Scale(parent, from_=low, to=high, orient="horizontal", style="Horizontal.TScale", command=changed)
        made.pack(fill="x")
        theme.seek_bar(made)
        made.bind("<Double-1>", lambda _event: (made.set(min(max(0, low), high)), "break")[1])
        self.controls.append(made)
        return made

    def color_row(self, parent, action) -> None:
        px = self.studio.px
        size = px(26)
        row = tk.Canvas(parent, height=size + 2, bg=theme.BG, highlightthickness=0, cursor="hand2")
        row.pack(fill="x", pady=(px(4), 0))
        for index, color in enumerate(COLORS):
            left = index * (size + px(6)) + 1
            row.create_oval(left, 1, left + size, size, fill=color, outline="#80808a")
        left = len(COLORS) * (size + px(6)) + 1
        self.controls.append(row)
        more = row.create_text(left + px(2), size / 2, text="Outra…", anchor="w", font=theme.BODY, fill=theme.TEXT)
        row.bind("<<ReelsTheme>>", lambda _event: (row.configure(bg=theme.BG), row.itemconfigure(more, fill=theme.TEXT)))

        def click(event) -> None:
            if not self.ready():
                return
            index = int(event.x // (size + px(6)))
            if index < len(COLORS):
                action(COLORS[index])
            else:
                chosen = colorchooser.askcolor(parent=self.window, title="Escolha a cor")[1]
                if chosen:
                    action(chosen)

        row.bind("<Button-1>", click)

    def group(self, parent, title: str, opened: bool = True) -> tk.Frame:
        return reels_tiles.fold(parent, title, opened)

    def draw_adjust(self, panel) -> None:
        px = self.studio.px
        self.tools(panel, [("Automático", self.auto_tone, "Acerta a luz e as cores sozinho, na hora."),
                           ("Zerar ajustes", self.plain_tone, "Zera a luz e as cores.")], pady=(px(4), 0))
        self.strength = self.slider(panel, "Força do filtro", 0, 100,
                                    lambda value: self.set_edits("força", strength=value), unit="%")
        whole = panel
        self.heading(panel, "Mudar as cores em")
        self.area = tk.StringVar(master=self.window, value="tudo")
        self.segment(panel, PLACES, self.area, self.place_area, 3)
        self.studio.flow(panel, "Mexa na pessoa, depois no fundo: cada um guarda os seus filtros e ajustes.", bg=theme.BG).pack(fill="x", pady=(px(4), 0))
        self.sliders = {}
        for title, items in SLIDERS.items():
            box = self.group(whole, title, title in ("Luz", "Cor"))
            for name, called, low, tip in items:
                self.sliders[name] = self.slider(box, called, low, 100,
                                                 lambda value, name=name: self.set_edits(name, **{name: value}), tip=tip)
        panel = whole
        box = self.group(panel, "Mudar uma cor só", False)
        self.hue = tk.StringVar(master=self.window, value="Azul")
        self.segment(box, {name: name for name in HUES}, self.hue, self.load_controls, 3)
        self.mixers = [self.slider(box, title, -100, 100, lambda value, index=index: self.set_mix(index, value))
                       for index, title in enumerate(("Matiz", "Saturação", "Luminosidade"))]
        box = self.group(panel, "Meus filtros", False)
        made = self.tools(box, (
            ("Copiar estilo de uma foto", self.pick_style, "Escolha uma foto bonita. As cores e a luz dela passam para a sua."),
            ("Repetir a última edição", self.repeat, "Põe nesta foto as mesmas cores e ajustes da última foto que você salvou."),
            ("Copiar estilo de um link", self.link_style, "Copie o link da foto de exemplo e clique aqui."),
            ("Salvar meus ajustes como filtro", self.save_look, "Guarda as cores que estão na tela para usar em outras fotos e vídeos."),
            ("Trazer filtros do Lightroom", self.bring_filters, "Aceita XMP, LRTEMPLATE, DNG, CUBE ou um ZIP com vários."),
            ("Copiar filtro de duas fotos", self.teach, "Salve a mesma foto do Instagram sem filtro e com filtro. O app compara as duas e "
                                                        "guarda a cor como filtro novo.")))
        self.mine_buttons, self.teach_button = made[:-1], made[-1]
        self.forget_button = reels_tiles.Tool(box, "Apagar este filtro", self.forget)
        self.studio.flow(whole, "Dois cliques num controle voltam ele ao zero.", bg=theme.BG).pack(fill="x", pady=(px(8), 0))

    def draw_crop(self, panel) -> None:
        px = self.studio.px
        self.heading(panel, "Formato", first=True)
        self.ratio = tk.StringVar(master=self.window, value="original")
        self.segment(panel, RATIO_NAMES, self.ratio, self.pick_ratio, 3)
        self.zoom = self.slider(panel, "Tamanho da foto", -100, 100, lambda value: self.set_edits("zoom", zoom=value))
        self.tools(panel, [("Preencher", lambda: self.fit_photo(False), "A foto cobre o formato todo; as pontas saem."),
                           ("Caber inteira", lambda: self.fit_photo(True), "Aparece a foto toda, com fundo no que sobra.")], pady=(px(4), 0))
        self.heading(panel, "Fundo quando sobra espaço")
        self.fill = tk.StringVar(master=self.window, value="desfocado")
        self.segment(panel, {"desfocado": "Borrado", "#000000": "Preto", "#ffffff": "Branco"}, self.fill,
                     lambda: self.set_edits("sobra", fill=self.fill.get()), 3)
        self.angle = self.slider(panel, "Endireitar", -45, 45, lambda value: self.set_edits("ângulo", angle=float(value)),
                                 unit="°")
        tilted = self.group(panel, "Foto torta", False)
        self.leans = {name: self.slider(tilted, title, -100, 100, lambda value, name=name: self.set_edits("inclinar", **{name: value}))
                      for name, title in (("lean", "Prédio torto (cima e baixo)"), ("side", "Foto tirada de lado"))}
        self.heading(panel, "Girar")
        self.tools(panel, [("Esquerda", lambda: self.turn(-1)), ("Direita", lambda: self.turn(1)), ("Espelhar", self.mirror)])
        self.studio.flow(panel, "Na foto: arraste para mudar de lugar, puxe um canto para aumentar ou diminuir e use ↻ para girar.", bg=theme.BG).pack(fill="x", pady=(px(10), 0))

    def draw_ai(self, panel) -> None:
        px = self.studio.px
        self.auto_button = self.button(panel, "Editar com IA", self.auto_edit, style="Bg.Primary.TButton",
                                       tip="A IA olha a foto, acha os rostos e acerta luz, cor e fundo.")
        self.auto_button.pack(fill="x")
        self.auto_text = tk.StringVar(master=self.window)
        self.studio.flow(panel, variable=self.auto_text, color=theme.TEXT, bg=theme.BG).pack(fill="x", pady=(px(8), 0))
        self.plan_box = tk.Frame(panel, bg=theme.BG)
        self.heading(self.plan_box, "Estilo", first=True)
        self.style = tk.StringVar(master=self.window, value="natural")
        self.segment(self.plan_box, auto.STYLES, self.style, lambda: self.set_plan(style=self.style.get()), 2)
        self.power = self.slider(self.plan_box, "Força da edição", 0, 150, lambda value: self.set_plan(power=value), unit="%")
        self.quality_box = tk.Frame(panel, bg=theme.BG)
        self.quality_box.pack(fill="x")
        panel = self.quality_box
        self.heading(panel, "Melhorar qualidade")
        self.way = tk.StringVar(master=self.window, value="ia")
        self.segment(panel, {"ia": "Com IA", "rapido": "Rápido, sem IA"}, self.way, lambda: None, 2)
        self.tools(panel, [("Nitidez", lambda: self.enhance(1), "Deixa mais nítida sem mudar o tamanho."),
                           ("2x maior", lambda: self.enhance(2), "Dobra a resolução, com mais detalhe."),
                           ("4x maior", lambda: self.enhance(4), "Para fotos pequenas. Vai até 4096 pixels.")], pady=(px(4), 0))
        self.size_text = tk.StringVar(master=self.window)
        self.studio.flow(panel, variable=self.size_text, bg=theme.BG).pack(fill="x", pady=(px(4), 0))
        panel = self.group(panel, "Várias fotos de uma vez", False)
        self.many_way = tk.StringVar(master=self.window, value="ia")
        self.segment(panel, {"ia": "IA em cada uma", "igual": "Igual a esta"}, self.many_way, lambda: None, 2)
        row = tk.Frame(panel, bg=theme.BG)
        row.pack(fill="x", pady=(px(6), 0))
        self.many_button = reels_tiles.tools(row, [("Escolher as fotos", self.pick_many)])[0]
        self.studio.flow(panel, "Salva todas prontas de uma vez. Igual a esta copia o filtro, os ajustes e o "
                                "formato.", bg=theme.BG).pack(fill="x", pady=(px(4), 0))

    def draw_retouch(self, panel) -> None:
        px = self.studio.px
        self.retouch = tk.StringVar(master=self.window, value="mancha")
        self.segment(panel, {"mancha": "Apagar mancha", "luz": "Iluminar um lugar"}, self.retouch, self.switch_retouch, 2)
        self.light_box, self.spot_box = tk.Frame(panel, bg=theme.BG), tk.Frame(panel, bg=theme.BG)
        self.studio.flow(self.light_box, "Clique na foto para pôr uma luz. Arraste para mudar de lugar.", bg=theme.BG).pack(
            fill="x", pady=(px(10), px(6)))
        self.tools(self.light_box, [("Pôr luz com IA", self.auto_light, "A IA acha os rostos e a pessoa e ilumina no lugar certo.")])
        self.light_controls = tk.Frame(self.light_box, bg=theme.BG)
        self.heading(self.light_controls, "Luz escolhida")
        box = self.light_controls
        self.light_power = self.slider(box, "Clarear ou escurecer", -100, 100, lambda value: self.set_light("força", power=value))
        self.light_size = self.slider(box, "Tamanho", 2, 100, lambda value: self.set_light("tamanho", size=value / 100))
        self.light_warmth = self.slider(box, "Fria ou quente", -100, 100, lambda value: self.set_light("cor", warmth=value))
        self.heading(box, "Onde ela pega")
        self.light_place = tk.StringVar(master=self.window, value="tudo")
        self.segment(box, PLACES, self.light_place, self.place_light, 3)
        self.tools(box, [("Tirar esta luz", self.drop_light)], pady=(px(6), 0))
        self.studio.flow(self.spot_box, "Clique ou pinte em cima da mancha, espinha ou sujeirinha.", color=theme.TEXT,
                         bg=theme.BG).pack(fill="x", pady=(px(10), px(4)))
        self.spot_size = self.slider(self.spot_box, "Tamanho do pincel", 1, 20, lambda _value: None)
        self.studio.flow(self.spot_box, "É para coisas pequenas. Um objeto grande deixa a área borrada; se não gostar, "
                                        "clique em Desfazer.", bg=theme.BG).pack(fill="x", pady=(px(8), 0))

    def draw_background(self, panel) -> None:
        px = self.studio.px
        self.heading(panel, "Como recortar", first=True)
        self.cut_way = tk.StringVar(master=self.window, value="ia")
        self.segment(panel, {"ia": "Com IA", "mao": "À mão"}, self.cut_way, self.sync_background, 2)
        self.cut_tip = tk.StringVar(master=self.window)
        self.studio.flow(panel, variable=self.cut_tip, bg=theme.BG).pack(fill="x", pady=(px(4), 0))
        self.again_button = reels_tiles.Tool(panel, "Recortar de novo", self.cut_again)
        self.controls.append(self.again_button)
        self.heading(panel, "Fundo")
        self.background_place = self.heading_last
        self.kind = tk.StringVar(master=self.window, value="")
        self.segment(panel, BACKGROUNDS, self.kind, self.pick_background, 3)
        self.background_extra = tk.Frame(panel, bg=theme.BG)
        self.background_extra.pack(fill="x")
        self.blur_box, self.color_box, self.picture_box = (tk.Frame(self.background_extra, bg=theme.BG) for _ in range(3))
        self.blur = self.slider(self.blur_box, "Quanto desfocar", 5, 100,
                                lambda value: self.set_background("desfoque", blur=value), unit="%")
        self.color_row(self.color_box, lambda color: self.set_background("cor", color=color))
        self.tools(self.picture_box, [("Trocar a foto do fundo", self.choose_picture)], pady=(px(6), 0))
        self.check_box = tk.Frame(self.background_extra, bg=theme.BG)
        self.heading(self.check_box, "Conferir o recorte")
        self.check_text = tk.StringVar(master=self.window)
        self.studio.flow(self.check_box, variable=self.check_text, color=theme.TEXT, bg=theme.BG).pack(
            fill="x", pady=(0, px(4)))
        self.tool = tk.StringVar(master=self.window, value="clicar")
        self.segment(self.check_box, {"clicar": "Clicar", "varinha": "Varinha", "devolver": "Devolver", "apagar": "Apagar"}, self.tool,
                     self.request, 2)
        self.brush = self.slider(self.check_box, "Tamanho do pincel ou alcance da varinha", 1, 40, lambda _value: self.wand_soon())
        self.show_gone = tk.BooleanVar(master=self.window, value=True)
        gone = ttk.Checkbutton(self.check_box, text="Mostrar em vermelho o que saiu", variable=self.show_gone, command=self.request,
                               style="Bg.TCheckbutton")
        gone.pack(anchor="w", pady=(px(6), 0))
        self.controls.append(gone)
        self.loading = True
        self.brush.set(10)
        self.spot_size.set(4)
        self.loading = False
        self.studio.flow(self.check_box, "Varinha: passe o mouse na foto; o vermelho mostra o que vai sair, e o clique apaga. "
                                         "Devolver e Apagar: pinte com o mouse. Clicar: tira ou devolve a parte marcada.",
                         bg=theme.BG).pack(fill="x", pady=(px(6), 0))

    def draw_text(self, panel) -> None:
        px = self.studio.px
        self.heading(panel, "Texto na foto", first=True)
        self.writing = tk.Text(panel, height=3, width=10, wrap="word", bg=theme.INPUT, fg=theme.TEXT, font=theme.BODY,
                               insertbackground=theme.TEXT, relief="flat", padx=px(8), pady=px(6), highlightthickness=1,
                               highlightbackground=theme.BORDER, highlightcolor=theme.ACCENT_MARK, undo=True)
        self.writing.pack(fill="x")
        self.writing.bind("<<Modified>>", self.typed)
        self.text_size = self.slider(panel, "Tamanho", 3, 30, lambda value: self.set_text("tamanho", size=value))
        self.heading(panel, "Estilo")
        self.text_look = tk.StringVar(master=self.window, value="contorno")
        self.segment(panel, LOOKS, self.text_look, lambda: self.set_text("estilo", look=self.text_look.get()), 3)
        self.heading(panel, "Letra")
        self.font = tk.StringVar(master=self.window, value="Arial")
        row = tk.Frame(panel, bg=theme.BG)
        row.pack(fill="x")
        self.font_box = ttk.Combobox(row, textvariable=self.font, values=list(FONTS), state="readonly", font=theme.BODY, width=14)
        self.font_box.pack(side="left", fill="x", expand=True)
        self.font_box.bind("<<ComboboxSelected>>", lambda _event: self.set_text("letra", font=self.font.get()))
        self.button(row, "Mais letras…", self.pick_font, style="Bg.TButton", tip="Todas as letras do seu computador, e as que você trouxer.").pack(
            side="right", padx=(px(6), 0))
        self.heading(panel, "Cor")
        self.color_row(panel, lambda color: self.set_text("cor", color=color))
        self.studio.flow(panel, "Arraste o texto na foto para mudar de lugar. Emoji também vale.", bg=theme.BG).pack(
            fill="x", pady=(px(10), 0))

    def pick_font(self) -> None:
        if not self.ready():
            return
        from reels_font_window import FontWindow
        self.font_window = FontWindow(self.window, self.studio.root, self.state.text.font, self.state.text.content, self.use_font,
                                      {name: engine.font_file(name) for name in FONTS})

    def use_font(self, name: str) -> None:
        if self.ready():
            self.font.set(name)
            self.set_text("letra", font=name)

    def draw_figures(self, panel) -> None:
        px = self.studio.px
        self.figure_box = tk.Frame(panel, bg=theme.BG)
        self.figure_size = self.slider(self.figure_box, "Tamanho", 5, 100, lambda value: self.set_figure("tamanho", size=value))
        self.figure_turn = self.slider(self.figure_box, "Girar", -180, 180, lambda value: self.set_figure("girar", turn=value),
                                       unit="°")
        self.figure_color = tk.Frame(self.figure_box, bg=theme.BG)
        self.color_row(self.figure_color, lambda color: self.set_figure("cor", color=color))
        self.figure_color.pack(fill="x", pady=(px(4), 0))
        self.figure_drop = reels_tiles.Tool(self.figure_box, "Tirar esta", self.drop_figure)
        self.controls.append(self.figure_drop)
        self.figure_drop.pack(fill="x", pady=(px(4), px(8)))
        self.brand_row = tk.Frame(panel, bg=theme.BG)
        self.brand_row.pack(fill="x", pady=(px(4), px(10)))
        made = reels_tiles.tools(self.brand_row, (
            ("Sua imagem ou logo…", self.pick_logo, "Escolha uma imagem do computador. PNG sem fundo fica melhor."),
            ("Esconder rosto, placa ou nome", lambda: self.add_figure("esconder"), "Cobre com quadradinhos. Arraste para cima do que quer esconder."),
            ("Esconder rostos com IA", self.hide_faces, "A IA acha todos os rostos e cobre com quadradinhos."),
            ("Procurar figurinhas…", self.find_figure, "Quase 2 mil, com busca por nome."),
            ("Minha marca", self.apply_brand, "Põe o seu logo e o seu @ no canto, com um clique."),
            ("Mudar marca…", self.edit_brand, "Logo, cores, letra, @ e o canto onde fica.")))
        self.figure_logo = made[0]
        self.controls.extend(made)
        self.figure_first = self.studio.flow(panel, "Clique numa figura para pôr na foto. Depois arraste para o lugar certo.",
                                             bg=theme.BG)
        self.figure_first.pack(fill="x", pady=(0, px(8)))
        self.palette = tk.Canvas(panel, bg=theme.BG, highlightthickness=0, cursor="hand2")
        self.palette.pack(fill="x")
        self.palette.bind("<Button-1>", self.click_palette)
        self.palette.bind("<<ReelsTheme>>", lambda _event: (self.palette.configure(bg=theme.BG), self.draw_palette()))
        self.palette_items = [(kind, "") for kind in KINDS.values() if kind != "esconder"] + [("emoji", item) for item in EMOJIS]
        self.palette_images: list = []
        self.palette_columns = 0
        self.palette.bind("<Configure>", self.fit_palette)

    def fit_palette(self, event) -> None:
        """Desenha as figuras quando a aba aparece ou muda de largura."""
        columns = max(1, event.width // self.studio.px(40))
        if columns != self.palette_columns:
            self.palette_columns = columns
            self.draw_palette()

    def find_figure(self) -> None:
        if self.ready():
            from reels_emoji_window import EmojiWindow
            self.emoji_window = EmojiWindow(self.window, self.studio.root, lambda emoji: self.add_figure("emoji", emoji))

    def draw_palette(self) -> None:
        view, cell, columns = self.palette, self.studio.px(40), self.palette_columns
        if not columns:
            return
        view.delete("all")
        self.palette_images = []
        for index, (kind, content) in enumerate(self.palette_items):
            image = ImageTk.PhotoImage(drawn(kind, content, "#ff3b3b", 0, round(cell * .8)), master=self.window)
            self.palette_images.append(image)
            view.create_image((index % columns + .5) * cell, (index // columns + .5) * cell, image=image)
        view.configure(height=-(-len(self.palette_items) // columns) * cell)

    def click_palette(self, event) -> None:
        cell = self.studio.px(40)
        columns = self.palette_columns
        column, index = event.x // cell, event.y // cell * columns + event.x // cell
        if column < columns and 0 <= index < len(self.palette_items):
            self.add_figure(*self.palette_items[index])

    def draw_border(self, panel) -> None:
        px = self.studio.px
        self.heading(panel, "Borda em volta da foto", first=True)
        self.border_size = self.slider(panel, "Largura", 0, 15, lambda value: self.set_border("largura", size=value))
        self.border_round = self.slider(panel, "Cantos redondos", 0, 100, lambda value: self.set_border("cantos", round=value))
        self.heading(panel, "Cor")
        self.color_row(panel, lambda color: self.set_border("cor", color=color))
        self.heading(panel, "Várias fotos numa só")
        self.join_button = reels_tiles.Tool(panel, "Fazer montagem…", self.pick_join)
        self.join_button.pack(anchor="w")
        self.studio.flow(panel, "De 2 a 9 fotos. Você vê a montagem enquanto mexe e depois continua a edição aqui.",
                         bg=theme.BG).pack(fill="x", pady=(px(6), 0))

    # -- estado ---------------------------------------------------------------
    def ready(self) -> bool:
        return self.state is not None and self.job is None

    def change(self, state: State, key: str) -> None:
        """Troca o estado; mexidas seguidas no mesmo controle viram um só Desfazer."""
        now = time.monotonic()
        if key != self.last_change[0] or now - self.last_change[1] > 1.2 or not self.past:
            self.past.append(self.state)
            # Cada recorte ou foto aumentada ocupa memória: guarda poucos.
            while len(self.past) > 60 or (len(self.past) > 2 and self.undo_bytes() > UNDO_BYTES):
                self.past.pop(0)
        self.last_change = (key, now)
        self.status_label.configure(fg=theme.TEXT)
        self.future.clear()
        self.state, self.saved, self.dirty = state, None, True
        self.figure = min(self.figure, len(state.stickers) - 1)
        self.keep_soon()
        self.sync()
        self.request()

    def undo_bytes(self) -> int:
        """Memória das fotos que só existem no Desfazer."""
        now = {id(self.state.base), id(self.state.cut), id(self.original), id(self.original_cut)}
        kept = {id(image): image for item in self.past for image in (item.base, item.cut, item.doubts) if image is not None}
        return sum(image.width * image.height * len(image.getbands()) for key, image in kept.items() if key not in now)

    def set_edits(self, key: str, **values) -> None:
        if self.ready():
            edits = replace(self.state.edits, **values)
            if key in ("formato", "girar", "espelhar", "arrastar", "zoom", "endireitar", "inclinar") and any(
                    item.kind == "esconder" for item in self.state.stickers):
                self.status.set("A foto mudou de lugar. Confira se o que você escondeu continua coberto.")
            self.change(replace(self.state, edits=engine.settle(edits, *self.state.base.size)), key)

    def set_ratio(self, ratio: str) -> None:
        """Formato novo: preenche, ou mostra a foto inteira quando mais da metade dela sumiria."""
        if self.ready():
            size, edits = self.state.base.size, replace(self.state.edits, ratio=ratio, zoom=0)
            flat = size[::-1] if edits.turns % 2 else size
            wide, tall = engine.crop_size(*flat, edits)
            zoom = engine.whole_zoom(*size, edits) if wide * tall < flat[0] * flat[1] * .5 else 0
            self.set_edits("formato", ratio=ratio, zoom=zoom, x=.5, y=.5)
            self.load_controls()

    def fit_photo(self, whole: bool) -> None:
        if self.ready():
            self.last_change = ("", 0.0)
            self.set_edits("tamanho", zoom=engine.whole_zoom(*self.state.base.size, self.state.edits) if whole else 0, x=.5, y=.5)
            self.load_controls()

    def pick_ratio(self) -> None:
        self.set_ratio(self.ratio.get())

    def pick_post(self, _event=None) -> None:
        self.post_box.selection_clear()
        if self.post.get() in POSTS or self.post.get() == POST_FREE:
            self.set_ratio(self.post.get() if self.post.get() in POSTS else "original")
            if self.ready() and self.tab.get() != "cortar":  # é onde se acerta o tamanho e o fundo
                self.tab.set("cortar")
                self.show_tab()

    def set_mix(self, index: int, value: int) -> None:
        """Muda o tom, a força ou a luz de uma cor só."""
        if self.ready():
            mix = {item[0]: list(item[1:]) for item in self.state.edits.mix}
            mix.setdefault(self.hue.get(), [0, 0, 0])[index] = value
            self.set_edits(f"cor {self.hue.get()} {index}",
                           mix=tuple((name, *mix[name]) for name in HUES if any(mix.get(name, ()))))

    def set_plan(self, **values) -> None:
        """Outro estilo ou outra força para a edição da IA."""
        if self.ready() and self.state.plan is not None:
            state = replace(self.state, **values)
            self.change(self.planned(state), "plano " + next(iter(values)))
            self.load_controls()

    def planned(self, state: State) -> State:
        """Aplica a sugestão da IA sem mexer no corte, no texto nem nas cores separadas."""
        made = auto.styled(state.plan, state.style, state.power)
        names = (*auto.NUMBERS, "filter", "strength", "lights")
        edits = replace(state.edits, **{name: getattr(made, name) for name in names})
        return replace(state, edits=engine.settle(edits, *state.base.size))

    def set_light(self, key: str, **values) -> None:
        lights = list(self.state.edits.lights) if self.ready() else []
        if 0 <= self.picked < len(lights):
            lights[self.picked] = replace(lights[self.picked], **values)
            self.set_edits(f"luz {self.picked} {key}", lights=tuple(lights))

    def drop_light(self) -> None:
        if self.ready() and 0 <= self.picked < len(self.state.edits.lights):
            lights = list(self.state.edits.lights)
            del lights[self.picked]
            self.picked = len(lights) - 1
            self.set_edits("tirar luz", lights=tuple(lights))
            self.last_change = ("", 0.0)
            self.load_controls()

    def switch_retouch(self) -> None:
        self.sync()
        self.request()

    def set_text(self, key: str, **values) -> None:
        if self.ready():
            self.change(replace(self.state, text=replace(self.state.text, **values)), "texto " + key)

    def set_border(self, key: str, **values) -> None:
        if self.ready():
            self.change(replace(self.state, border=replace(self.state.border, **values)), "moldura " + key)
            if key == "cor" and not self.state.border.size:  # escolheu a cor antes da largura
                self.border_size.set(4)

    def add_figure(self, kind: str, content: str = "") -> None:
        if not self.ready():
            return
        stickers = self.state.stickers
        if len(stickers) >= MAX_STICKERS:
            self.status.set(f"Já são {MAX_STICKERS} figuras. Tire uma para pôr outra.")
            return
        step = .04 * (len(stickers) % 5)  # uma nova não cobre a anterior
        self.figure = len(stickers)
        self.change(replace(self.state, stickers=(*stickers, Sticker(kind, .5 + step, .5 + step, content=content))), "figura nova")
        self.last_change = ("", 0.0)
        self.status.set("Arraste para cima do que quer esconder." if kind == "esconder" else "Arraste a figura para o lugar certo.")
        self.load_controls()

    def hide_faces(self) -> None:
        """A IA acha os rostos na foto já cortada e põe um "Esconder" em cima de cada um."""
        if not self.ready():
            return
        state, helper = self.state, Helper(self.studio.root)
        self.helper = helper
        self.begin("faces", "Procurando os rostos…",
                   lambda report, progress: helper.faces(engine.frame(state.base.convert("RGB"), state.edits).convert("RGB")))

    def faces_found(self, faces) -> None:
        stickers = self.state.stickers
        wide, high = self.out_shape()
        room = MAX_STICKERS - len(stickers)
        made = tuple(Sticker("esconder", x, y, size=max(3, min(100, round(max(w * wide, h * high) * 1.25 / min(wide, high) * 100))))
                     for x, y, w, h in faces[:max(0, room)])
        if made:
            self.figure = len(stickers)
            self.change(replace(self.state, stickers=(*stickers, *made)), "esconder rostos")
            self.last_change = ("", 0.0)
            self.load_controls()
        self.status.set("Não achei rosto nesta foto. Use Esconder e arraste para cima." if not faces else
                        f"Cobri {len(made)} de {len(faces)} rostos. Confira se não faltou nenhum." if len(made) < len(faces) else
                        "Rosto coberto. Confira antes de salvar." if len(made) == 1 else f"{len(made)} rostos cobertos. Confira se não faltou nenhum.")

    def out_shape(self) -> tuple[int, int]:
        size, edits = self.state.base.size, self.state.edits
        return engine.crop_size(*(size[::-1] if edits.turns % 2 else size), edits)

    def set_figure(self, key: str, **values) -> None:
        stickers = list(self.state.stickers) if self.ready() else []
        if 0 <= self.figure < len(stickers):
            stickers[self.figure] = replace(stickers[self.figure], **values)
            self.change(replace(self.state, stickers=tuple(stickers)), f"figura {self.figure} {key}")

    def drop_figure(self) -> None:
        if self.ready() and self.tab.get() in ON_FIGURES and 0 <= self.figure < len(self.state.stickers):
            stickers = list(self.state.stickers)
            del stickers[self.figure]
            self.figure = -1
            self.change(replace(self.state, stickers=tuple(stickers)), "tirar figura")
            self.last_change = ("", 0.0)

    def pick_logo(self) -> None:
        name = filedialog.askopenfilename(parent=self.window, title="Escolha a imagem ou logo", filetypes=PHOTO_TYPES)
        if name:
            self.add_picture(name)

    def add_picture(self, name) -> None:
        if not self.ready():
            return
        if picture_ok(str(name)):
            self.add_figure("imagem", str(name))
        else:
            self.fail("Não consegui abrir esta imagem. Escolha outra.")

    def apply_brand(self) -> None:
        if not self.ready():
            return
        import reels_brand
        brand = reels_brand.load(self.studio.root)
        if brand is None:
            self.edit_brand(apply=True)
        else:
            self.put_brand(brand)

    def put_brand(self, brand) -> None:
        """O logo e o @ entram como figuras comuns; aplicar de novo troca as de antes."""
        import reels_brand
        root, stickers = self.studio.root, self.state.stickers
        kept = tuple(item for item in stickers if item.kind != "imagem" or not reels_brand.ours(root, item.content))
        try:
            made = tuple(reels_brand.stickers(root, brand, engine.frame(self.source_small(self.state), self.state.edits).size))
        except (OSError, ValueError):
            self.fail("Não consegui preparar a sua marca. Confira se há espaço no disco.")
            return
        if len(kept) + len(made) > MAX_STICKERS:
            self.status.set(f"Cabem {MAX_STICKERS} figuras. Tire uma para pôr a sua marca.")
            return
        if made or len(kept) != len(stickers):
            self.figure = len(kept) if made else -1
            self.change(replace(self.state, stickers=kept + made), "marca")
            self.last_change = ("", 0.0)
            self.load_controls()
        self.status.set("Marca na foto. Dá para arrastar, mudar o tamanho ou tirar." if made else
                        "Sua marca ainda não tem logo nem @. Clique em “Mudar marca…”.")

    def edit_brand(self, apply: bool = False) -> None:
        """Abre a janela da marca; se a foto já tinha a marca, ela é atualizada."""
        if not self.ready():
            return
        import reels_brand
        import reels_brand_window
        root, state = self.studio.root, self.state
        others = tuple(item for item in state.stickers if item.kind != "imagem" or not reels_brand.ours(root, item.content))
        photo = engine.render(engine.frame(self.source_small(state), state.edits), replace(state.edits, **PLAIN), state.text, stickers=others,
                              border=state.border)

        def done(brand) -> None:
            if brand is None:
                self.status.set("Marca apagada. A foto continua como está.")
            elif self.ready() and (apply or any(item.kind == "imagem" and reels_brand.ours(root, item.content) for item in self.state.stickers)):
                self.put_brand(brand)
            else:
                self.status.set("Marca guardada. Clique em “Minha marca” para pôr na foto.")
        reels_brand_window.show(self, self.window, root, done, photo)

    def set_background(self, key: str, **values) -> None:
        if self.ready():
            self.change(replace(self.state, background=replace(self.state.background, **values)), "fundo " + key)

    def typed(self, _event=None) -> None:
        if not self.writing.edit_modified():
            return
        self.writing.edit_modified(False)
        content = self.writing.get("1.0", "end-1c")[:300]
        if not self.loading and self.ready() and content != self.state.text.content:
            self.set_text("escrita", content=content)

    def undo(self) -> None:
        self.travel(self.past, self.future)

    def redo(self) -> None:
        self.travel(self.future, self.past)

    def travel(self, origin: list, other: list) -> None:
        if not self.ready() or not origin:
            return
        other.append(self.state)
        self.state, self.saved, self.dirty, self.last_change = origin.pop(), None, True, ("", 0.0)
        self.picked = min(self.picked, len(self.state.edits.lights) - 1)
        self.figure = min(self.figure, len(self.state.stickers) - 1)
        self.keep_soon()
        self.load_controls()
        self.sync()
        self.request()

    def reset(self) -> None:
        if self.ready():
            self.picked = -1
            self.change(State(self.original, cut=self.original_cut,
                              background=Background("transparente") if self.original_cut else Background()), "tudo")
            self.load_controls()
            self.status.set("Foto original de volta. Se não era isso, clique em Desfazer.")

    def load_controls(self) -> None:
        """Põe nos controles os valores do estado atual, sem disparar mudanças."""
        if self.state is None:
            return
        self.loading = True
        frozen = [item for item in self.controls if isinstance(item, ttk.Scale) and item.instate(("disabled",))]
        for item in frozen:  # controle desligado ignora o valor novo
            item.state(("!disabled",))
        edits, text, background = self.state.edits, self.state.text, self.state.background
        for name, slider in self.sliders.items():
            slider.set(getattr(edits, name))
        self.strength.set(edits.strength)
        self.area.set(edits.area if self.state.cut is not None else "tudo")
        for name, slider in self.leans.items():
            slider.set(getattr(edits, name))
        for slider, value in zip(self.mixers, next((item[1:] for item in edits.mix if item[0] == self.hue.get()), (0, 0, 0))):
            slider.set(value)
        self.style.set(self.state.style)
        self.power.set(self.state.power)
        if 0 <= self.picked < len(edits.lights):
            light = edits.lights[self.picked]
            self.light_power.set(light.power)
            self.light_size.set(light.size * 100)
            self.light_warmth.set(light.warmth)
            self.light_place.set(light.where)
        if 0 <= self.figure < len(self.state.stickers):
            self.figure_size.set(self.state.stickers[self.figure].size)
            self.figure_turn.set(self.state.stickers[self.figure].turn)
        self.border_size.set(self.state.border.size)
        self.border_round.set(self.state.border.round)
        self.zoom.set(edits.zoom)
        self.fill.set(edits.fill)
        self.angle.set(edits.angle)
        self.ratio.set(edits.ratio)
        post = POSTS.get(edits.ratio)
        self.post.set(post.title if post else POST_HINT)
        self.post_text.set(f"Vai sair em {post.width} × {post.height}. Arraste a foto para enquadrar." if post else
                           "A foto sai já no tamanho certo da rede.")
        self.kind.set(background.kind)
        self.blur.set(background.blur)
        self.text_size.set(text.size)
        self.text_look.set(text.look)
        self.font.set(text.font)
        if self.writing.get("1.0", "end-1c") != text.content:
            self.writing.delete("1.0", "end")
            self.writing.insert("1.0", text.content)
        self.writing.update_idletasks()
        self.writing.edit_modified(False)
        for item in frozen:
            item.state(("disabled",))
        self.loading = False

    def turn(self, way: int) -> None:
        if self.ready():
            edits = self.state.edits
            x, y = (1 - edits.y, edits.x) if way > 0 else (edits.y, 1 - edits.x)
            # Com a foto espelhada, girar para a direita na tela é girar para a esquerda antes do espelho.
            turns = (edits.turns + (-way if edits.flip else way)) % 4
            self.set_edits("girar", turns=turns, x=x, y=y)
            self.last_change = ("", 0.0)

    def mirror(self) -> None:
        if self.ready():
            edits = self.state.edits
            self.set_edits("espelhar", flip=not edits.flip, x=1 - edits.x, angle=-edits.angle)
            self.last_change = ("", 0.0)
            self.load_controls()

    def compare(self, on: bool | None = None) -> None:
        """Liga ou desliga a linha de antes e depois."""
        on = not self.comparing if on is None else on
        if self.ready():
            self.comparing, self.divide = on, .5
            self.compare_button.configure(text="Sair da comparação" if on else "Antes e depois")
            self.view.delete("marca", "pincel")
            self.request()

    # -- abrir e salvar --------------------------------------------------------
    def keep_changes(self) -> bool:
        """Guarda a edição para continuar depois. Só pergunta quando não deu para guardar."""
        if self.dirty:
            self.keep_now(wait=True)
        return self.dirty and not self.draft_ok and not messagebox.askyesno(
            "Editar foto", "Você ainda não salvou esta foto e não consegui guardar a edição. Descartar as mudanças?",
            parent=self.window)

    # -- continuar depois ------------------------------------------------------
    def keep_soon(self) -> None:
        """Guarda sozinho quando a pessoa para de mexer."""
        if self.draft_due is not None:
            self.window.after_cancel(self.draft_due)
        self.draft_due = self.window.after(2500, self.keep_now)

    def keep_now(self, wait: bool = False) -> None:
        if self.draft_due is not None:
            self.window.after_cancel(self.draft_due)
            self.draft_due = None
        busy = self.draft_thread is not None and self.draft_thread.is_alive()
        if busy and not wait:
            self.keep_soon()
            return
        if busy:
            self.draft_thread.join()
        if self.state is None or self.source is None:
            return
        self.draft = self.draft or self.drafts.new()
        parts = (self.draft, self.source, self.original, self.original_cut, self.state, not self.dirty)

        def run() -> None:
            try:
                self.drafts.write(*parts)
                self.draft_ok = True
            except Exception:  # disco cheio, pasta sem permissão: a edição na tela não pode parar por isso
                self.draft_ok = False
                self.studio.history.append(traceback.format_exc())

        self.draft_thread = Thread(target=run, daemon=False)
        self.draft_thread.start()
        if wait:
            self.draft_thread.join()

    def resume_menu(self) -> None:
        found = [item for item in self.drafts.list() if item[0] != self.draft]
        menu = tk.Menu(self.window, tearoff=False, font=theme.BODY, bg=theme.INPUT, fg=theme.TEXT,
                       activebackground=theme.ACCENT_MARK, activeforeground="white")
        self.menu_images = []
        today = time.strftime("%d/%m")
        for code, name, when, mini, done in found:
            day, hour = time.strftime("%d/%m", time.localtime(when)), time.strftime("%H:%M", time.localtime(when))
            label = f"  {'✓ ' if done else ''}{name if len(name) < 34 else name[:31] + '…'}   {'hoje' if day == today else day}, {hour}"
            try:
                with Image.open(mini) as opened:
                    image = ImageTk.PhotoImage(ImageOps.fit(opened.convert("RGB"), (self.studio.px(36),) * 2), master=self.window)
                self.menu_images.append(image)
                menu.add_command(label=label, image=image, compound="left", command=lambda code=code: self.resume(code))
            except OSError:
                menu.add_command(label=label, command=lambda code=code: self.resume(code))
        if found:
            menu.add_separator()
            menu.add_command(label="Limpar esta lista", command=lambda: self.forget_drafts([item[0] for item in found]))
        else:
            menu.add_command(label="Nenhuma outra foto guardada", state="disabled")
        button = self.resume_button
        menu.tk_popup(button.winfo_rootx(), button.winfo_rooty() + button.winfo_height())

    def models_menu(self) -> None:
        import reels_photo_models as models
        look = dict(tearoff=False, font=theme.BODY, bg=theme.INPUT, fg=theme.TEXT, activebackground=theme.ACCENT_MARK,
                    activeforeground="white", disabledforeground=theme.MUTED)
        menu, root, ready = tk.Menu(self.window, **look), self.studio.root, "normal" if self.ready() else "disabled"
        mine = models.names(root)
        if not mine and self.ready():  # nada guardado: abre direto a galeria
            self.open_designs()
            return
        menu.add_command(label="Modelos prontos…", state=ready, command=self.open_designs)
        menu.add_separator()
        for name in mine:
            menu.add_command(label=name, state=ready, command=lambda name=name: self.use_model(name))
        if mine:
            menu.add_separator()
        menu.add_command(label="Guardar esta edição como modelo…", state=ready, command=self.keep_model)
        if mine:
            away = tk.Menu(menu, **look)
            for name in mine:
                away.add_command(label=name, command=lambda name=name: self.drop_model(name))
            menu.add_cascade(label="Apagar um modelo", menu=away)
        button = self.models_button
        menu.tk_popup(button.winfo_rootx(), button.winfo_rooty() + button.winfo_height())

    def open_designs(self) -> None:
        """Galeria de artes prontas, já com a foto que está na tela."""
        if not self.ready():
            return
        from reels_design_window import DesignWindow
        state, clean = self.state, dict(text=Text(), border=Border(), stickers=())
        memory = self.design_memory if self.source.name == "Arte.png" else None
        try:
            photo = cut = None
            if memory is None:
                self.status.set("Abrindo os modelos…")
                self.window.update_idletasks()
                photo = self.result(replace(state, **clean)).convert("RGB")
                if state.cut is not None:
                    cut = self.result(replace(state, background=Background("transparente"), **clean))
                    cut = cut if cut.mode == "RGBA" else None
        except ValueError as error:
            self.fail(str(error))
            return
        self.status.set("")
        self.designer = DesignWindow(self.window, self.studio.root, photo, cut, files=self.used_photos()[:1], read=read_photo, types=PHOTO_TYPES,
                                     make_cut=self.design_cut, fetch=self.design_link, done=self.use_design, memory=memory)

    def design_cut(self, photo, progress):
        cut, _doubts = Helper(self.studio.root).cutout(photo, progress)
        return cut if ImageStat.Stat(cut.getchannel("A")).mean[0] / 255 > .004 else None

    def design_link(self, use, wrong) -> None:
        """Entrega para ``use`` quem baixa a imagem do link copiado; ``wrong`` recebe o aviso."""
        from reels_photo_link import PhotoLinkError, address_from
        try:
            text = self.window.clipboard_get().strip()
            address_from(text)
        except tk.TclError:
            wrong("Copie primeiro o link do modelo e clique de novo.")
        except PhotoLinkError as error:
            wrong(str(error))
        else:
            use(lambda report: self.fetch(text, report))

    def use_design(self, make, files: list[Path], memory: dict) -> None:
        if self.job is not None or self.keep_changes():
            return
        self.back, self.joined, self.design_memory = None, files, memory
        self.begin("open", "Fazendo a arte em tamanho grande…", lambda report, progress: (Path("Arte.png"), (make(), None)))

    def use_model(self, name: str) -> None:
        import reels_photo_models as models
        if not self.ready():
            return
        try:
            state = models.use(self.studio.root, name, self.state)
        except (OSError, ValueError, KeyError, TypeError):
            self.fail(f"Não consegui abrir o modelo “{name}”.")
            return
        self.change(state, "modelo")
        self.last_change, self.figure = ("", 0.0), -1
        self.load_controls()
        self.status.set(f"Modelo “{name}” aplicado." + (" Troque o texto em Escrever." if state.text.content.strip() else ""))

    def keep_model(self) -> None:
        import reels_photo_models as models
        if not self.ready():
            return
        name = reels_sheet.ask("Guardar modelo", "Nome do modelo:", parent=self.window)
        if name is not None:
            try:
                self.status.set(f"Modelo “{models.keep(self.studio.root, name, self.state)}” guardado. Ele fica no botão Modelos.")
            except ValueError as error:
                self.fail(str(error))
            except OSError:
                self.fail("Não consegui guardar o modelo. Confira se há espaço no disco.")

    def drop_model(self, name: str) -> None:
        import reels_photo_models as models
        if messagebox.askyesno("Apagar modelo", f"Apagar o modelo “{name}”?", parent=self.window):
            models.drop(self.studio.root, name)
            self.status.set(f"Modelo “{name}” apagado.")

    def resume(self, code: str) -> None:
        if self.job is not None or self.keep_changes():
            return
        self.back = None
        self.begin("resume", "Abrindo de onde você parou…",
                   lambda report, progress: (code, self.drafts.read(code, State, read_with_alpha)))

    def forget_drafts(self, codes: list[str]) -> None:
        if messagebox.askyesno("Editar foto", "Apagar as edições guardadas desta lista? As fotos já salvas não são apagadas.",
                               parent=self.window):
            for code in codes:
                self.drafts.drop(code)
            self.last_look = None
            self.sync()

    # -- montagem de fotos -----------------------------------------------------
    def pick_join(self, names=()) -> None:
        if self.job is not None:
            return
        from reels_collage_window import CollageWindow
        self.collage = CollageWindow(self.window, read_photo, PHOTO_TYPES, self.use_join, names)

    def use_join(self, make, files: list[Path]) -> None:
        if self.job is not None or self.keep_changes():
            return
        self.back, self.joined = None, files
        self.begin("open", "Montando as fotos…", lambda report, progress: (Path("Montagem.png"), (make(), None)))

    def pick(self) -> None:
        name = filedialog.askopenfilename(parent=self.window, title="Escolha a foto", filetypes=PHOTO_TYPES)
        if name:
            self.open_photo(Path(name))

    def paste(self) -> None:
        """Ctrl+V: foto copiada de um site ou do Explorador, ou link."""
        from PIL import ImageGrab
        try:
            found = ImageGrab.grabclipboard()
        except (OSError, ValueError, NotImplementedError):
            found = None
        if isinstance(found, list):
            path = next((Path(name) for name in found if Path(name).suffix.casefold() in PHOTO_SUFFIXES), None)
            if path is not None:
                self.open_photo(path)
        elif found is not None:
            if self.job is None and not self.keep_changes():
                self.begin("open", "Abrindo a foto…", lambda report, progress: (Path("Foto colada.png"),
                                                                                (found.convert("RGB"), None)))
                self.back = None
        else:
            self.paste_link()

    def paste_link(self, then=None) -> None:
        """Abre a foto do link copiado, ou entrega para ``then`` quem a busca."""
        from reels_photo_link import PhotoLinkError, address_from
        if self.job is not None:
            return
        try:
            text = self.window.clipboard_get().strip()
            address_from(text)
        except tk.TclError:
            self.fail("Copie primeiro o link da foto e clique de novo.")
            return
        except PhotoLinkError as error:
            self.fail(str(error))
            return
        if then is not None:
            then(lambda report: self.fetch(text, report))
        elif not self.keep_changes():
            self.back = None

            def work(report, progress):
                path = self.fetch(text, report)
                return path, read_with_alpha(path)

            self.begin("open", "Procurando a foto…", work)

    def fetch(self, text: str, report) -> Path:
        from reels_photo_link import PhotoLinkError, fetch
        try:
            found = fetch(self.studio.root, text, report)
        except PhotoLinkError as error:
            raise PhotoAIError(str(error)) from error
        return Path(found[0] if isinstance(found, (list, tuple)) else found)

    # -- filtros da pessoa ----------------------------------------------------------------------
    def pick_style(self) -> None:
        if self.ready():
            name = filedialog.askopenfilename(parent=self.window, title="Escolha a foto de exemplo", filetypes=PHOTO_TYPES)
            if name:
                self.copy_style(lambda report: Path(name))

    def link_style(self) -> None:
        if self.ready():
            self.paste_link(self.copy_style)

    def copy_style(self, find) -> None:
        """Passa a luz e as cores de uma foto de exemplo para a foto aberta, como filtro novo."""
        photo, folder = self.state.cut or self.state.base, self.studio.root / "Filtros"

        def work(report, progress):
            import reels_lightroom
            path = find(report)
            report("Copiando as cores…")
            return "estilo", [reels_lightroom.keep("Estilo copiado", reels_lightroom.like(photo, read_photo(path, max_edge=1024)), folder,
                                                   "copiado de uma foto")], [], False

        self.begin("filters", "Abrindo a foto de exemplo…", work)

    def repeat(self) -> None:
        """Repete as cores da última foto salva. Corte, giro e pontos de luz são de cada foto e não passam."""
        if self.ready() and self.last_edits is not None:
            now, old = self.state.edits, self.last_edits
            edits = replace(old, filter=old.filter if old.filter in FILTERS else "Original",
                            **{name: getattr(now, name) for name in ("lights", "ratio", "zoom", "x", "y", "turns", "flip", "angle", "fill", "lean", "side", "area", "other")})
            self.change(replace(self.state, edits=edits), "repetir")
            self.last_change = ("", 0.0)
            self.load_controls()
            self.status.set("Mesmas cores da última foto. Se não gostar, clique em Desfazer.")

    def save_look(self) -> None:
        if not self.ready():
            return
        name = reels_sheet.ask("Salvar como filtro", "Nome do seu filtro:", parent=self.window)
        if name and name.strip():
            edits, folder = self.state.edits, self.studio.root / "Filtros"

            def work(report, progress):
                import reels_lightroom
                return "ajustes", [reels_lightroom.from_edits(name, edits, folder)], [], False

            self.begin("filters", "Guardando o filtro…", work)

    def bring_filters(self) -> None:
        if self.job is not None:
            return
        names = filedialog.askopenfilenames(parent=self.window, title="Escolha os filtros", filetypes=(
            ("Filtros", "*.xmp *.lrtemplate *.dng *.cube *.zip"),))
        if names:
            folder = self.studio.root / "Filtros"

            def work(report, progress):
                import reels_lightroom
                return ("arquivos", *reels_lightroom.bring(names, folder))

            self.begin("filters", "Lendo os filtros…", work)

    def filters_came(self, way: str, made: list[str], wrong: list[str], partial: bool) -> None:
        if not made:
            self.fail(f"Nenhum filtro entrou. {wrong[0] if wrong else ''}")
            return
        self.draw_strip()
        if self.state is not None:
            clean = dict.fromkeys(("brightness", "contrast", "saturation", "warmth", "highlights", "shadows", "fade", "tint", "haze",
                                   "exposure"), 0) if way != "arquivos" else {}
            if clean:  # essas cores já estão dentro do filtro novo
                clean["mix"] = ()
            if way == "ajustes":  # canto escuro não cabe no filtro: continua como ajuste desta foto
                old = self.state.edits
                clean["vignette"] = min(100, round(old.vignette + FILTERS[old.filter].get("vignette", 0) * old.strength))
            self.change(replace(self.state, edits=replace(self.state.edits, filter=made[-1], strength=100, **clean)), "filtro")
            self.last_change = ("", 0.0)
            self.load_controls()
        if way == "estilo":
            text = f"Cores copiadas no filtro “{made[0]}”. Se ficou forte, baixe a Força do filtro."
        elif way == "ajustes":
            text = f"Filtro “{made[0]}” guardado. Ele também aparece nos vídeos."
        else:
            text = (f"Filtro “{made[0]}” pronto." if len(made) == 1 else f"{len(made)} filtros prontos.") + " Estão no começo da fila de filtros."
            text += " Parte dele usa um perfil da Adobe e ficou de fora." if partial else ""
            text += f" Não consegui {len(wrong)}: {wrong[0]}" if wrong else ""
        self.status.set(text)

    def open_photo(self, path: Path, back: int | None = None) -> None:
        if self.job is not None:
            self.status.set("Espere terminar para abrir outra foto.")
            return
        if self.keep_changes():
            return
        path, self.back = Path(path), back
        if path.suffix.casefold() == ".psd":
            self.open_psd(path)
            return
        self.begin("open", "Abrindo a foto…", lambda report, progress: (path, read_with_alpha(path)))

    def open_psd(self, path: Path) -> None:
        """Um .psd daqui continua de onde a outra pessoa parou; o de outro programa abre como foto."""
        import reels_photo_send as sending
        if not sending.has_edit(path):
            self.begin("layers", "Separando as partes…", lambda report, progress: (path, self.read_layers(path)))
            return

        def work(report, progress):
            code, note = sending.receive(path, self.drafts)
            try:
                return code, self.drafts.read(code, State, read_with_alpha), note
            except Exception as error:
                self.drafts.drop(code)
                raise sending.SendError("Este arquivo está incompleto ou estragado. Peça para mandarem de novo.") from error

        self.begin("received", "Abrindo a edição que mandaram…", work)

    def read_layers(self, path: Path):
        import reels_photo_send as sending
        import tempfile
        scratch = self.studio.root / "Temp"
        scratch.mkdir(exist_ok=True)
        try:
            return sending.split(path, Path(tempfile.mkdtemp(prefix="foto_psd_", dir=scratch)), MAX_STICKERS)
        except sending.SendError:
            raise
        except ValueError:  # tipo de PSD que só abre inteiro
            return sending.flat(path), [], None

    def layers_came(self, path: Path, photo, found, same) -> None:
        if found and not same and not messagebox.askyesno(
                "Abrir em partes", "Separando as partes, a imagem fica um pouco diferente, porque ela usa efeitos de outro programa.\n\n"
                "Abrir em partes mesmo assim? Se escolher Não, abre como uma foto só.", parent=self.window):
            import reels_photo_send as sending
            photo, found = sending.flat(path), []
        self.opened(path, photo, None)
        if found:
            self.change(replace(self.state, stickers=tuple(found)), "camadas")
            self.past.clear()
            self.tab.set("figuras")
            self.show_tab()
        self.status.set("Cada parte virou uma figura: clique nela para mover, aumentar ou tirar." if found else
                        "Abri como uma foto só: este arquivo não tem partes separadas.")
        self.sync()

    def send(self) -> None:
        """Cria o .psd com as camadas e a edição inteira, e mostra o arquivo na pasta."""
        if not self.ready():
            return
        state = self.state
        if any(item.kind == "esconder" for item in state.stickers) and not messagebox.askyesno(
                "Mandar para alguém", "Você escondeu uma parte da foto. Neste arquivo vai também a foto original, então quem receber "
                "consegue ver o que está escondido.\n\nCriar assim mesmo?", default="no", icon="warning", parent=self.window):
            return
        note = reels_sheet.ask("Mandar para alguém", "Quer deixar um recado? Pode ficar em branco.", parent=self.window)
        if note is None:
            return
        import reels_photo_send as sending
        self.keep_now(wait=True)
        if not self.draft_ok or self.draft is None:
            self.fail("Não consegui preparar o arquivo. Confira se há espaço no disco.")
            return
        code, original = self.draft, self.original_cut or self.original
        folder = reels_places.photos(self.studio.root)

        def work(report, progress):
            gone = missing(state.stickers)
            if gone:
                raise ValueError(f"A imagem {gone[0]} não está mais no lugar. Tire essa figura ou ponha de novo.")
            person = self.person(state)
            source = engine.compose(state.base, state.cut, state.background, self.picture(state.background.picture))
            found = sending.layers(original, state, source, person, lambda image: engine.shine(image, state.edits.lights, person))
            return sending.send(folder, self.drafts, code, note.strip(), found)

        self.begin("send", "Criando o arquivo para mandar…", work)

    def sent(self, path: Path) -> None:
        self.status.set(f"Pronto! É só mandar o arquivo {path.name}. Pelo WhatsApp, mande como documento.")
        if self.show_sent:
            subprocess.Popen(f'explorer.exe /select,"{path}"')

    def opened(self, path: Path, photo: Image.Image, cut: Image.Image | None) -> None:
        self.source, self.original, self.original_cut = path, photo, cut
        self.cache.clear()
        self.pictures.clear()
        self.past, self.future, self.saved, self.dirty = [], [], None, False
        self.last_change, self.picked, self.figure, self.draft = ("", 0.0), -1, -1, None
        self.near, self.aim, self.sharp = 1.0, (.5, .5), None
        self.state = State(photo, cut=cut, background=Background("transparente") if cut else Background())
        self.name_text.set(path.name if len(path.name) < 48 else path.name[:44] + "…")
        self.status.set("Escolha um filtro embaixo da foto ou uma ferramenta ao lado.")
        self.load_controls()
        self.request()

    def result(self, state: State, exact: bool = True) -> Image.Image:
        """A foto pronta, no tamanho grande."""
        gone = missing(state.stickers)
        if gone:
            raise ValueError(f"A imagem {gone[0]} não está mais no lugar. Tire essa figura ou ponha de novo.")
        source = engine.compose(state.base, state.cut, state.background, self.picture(state.background.picture))
        return engine.render(engine.shine(source, state.edits.lights, self.person(state)), state.edits, state.text,
                             exact=exact, stickers=state.stickers, border=state.border, person=self.person(state))

    @staticmethod
    def person(state: State, small=None) -> Image.Image | None:
        """Onde está a pessoa, para luzes e cores que pegam só nela ou só no fundo."""
        if state.cut is None or state.edits.area == "tudo" and all(light.where == "tudo" for light in state.edits.lights):
            return None
        return (small(state.cut) if small else state.cut).getchannel("A")

    def picture(self, path: Path | None) -> Image.Image | None:
        if path is None:
            return None
        if path not in self.pictures:
            self.pictures[path] = read_photo(path)
        return self.pictures[path]

    def save(self) -> None:
        if not self.ready():
            return
        from reels_postcheck import photo_alert
        from reels_save_window import SaveWindow
        sizes, clear = self.sizes(), self.state.cut is not None and self.state.background.kind == "transparente"
        kinds = {"png": "PNG"} if clear else {"jpg": "JPG", "png": "PNG"}

        def note(chosen: dict) -> str:
            if clear:
                return "Sem fundo só dá para salvar em PNG."
            if chosen["tipo"] == "png":
                return "PNG não perde nada, mas o arquivo fica bem maior."
            return {"95": "Melhor imagem. É o indicado para postar.", "85": "Quase igual, com arquivo menor.",
                    "70": "Arquivo leve, bom para mandar por mensagem."}[chosen["qualidade"]]
        self.save_window = SaveWindow(self.window, self.studio.root, "foto", "Salvar foto", [
            ("tipo", "Formato", kinds), ("qualidade", "Qualidade", {"95": "Alta", "85": "Média", "70": "Leve"}),
            ("tamanho", "Tamanho", {key: name for key, (name, _size) in sizes.items()})],
            lambda chosen: self.save_as(chosen, sizes[chosen["tamanho"]][1]), action="Salvar foto", note=note,
            off=lambda chosen: ("qualidade",) if chosen["tipo"] == "png" else (), alert=photo_alert(self.used_photos()))

    def used_photos(self) -> list[Path]:
        """Arquivos que entram na foto salva, para procurar marca de IA."""
        state = self.state
        found = [*(self.joined if self.source.name in ("Montagem.png", "Arte.png") else [self.source])]
        if state.background.kind == "foto" and state.background.picture is not None:
            found.append(state.background.picture)
        found += [Path(item.content) for item in state.stickers if item.kind == "imagem"]
        return found

    def sizes(self) -> dict:
        """Tamanhos que valem para esta foto: {chave: (nome, (largura, altura))}. Nunca estica além do que ela tem."""
        edits, (width, height) = self.state.edits, self.state.base.size
        flat = (height, width) if edits.turns % 2 else (width, height)
        wide, tall = engine.crop_size(*flat, edits)
        if edits.zoom < 0:  # com sobra em volta, vale o tamanho em que a foto não encolhe demais
            less = min(1.0, max(flat) / max(wide, tall))
            wide, tall = wide * less, tall * less
        full, found, post = (max(1, round(wide)), max(1, round(tall))), {}, POSTS.get(edits.ratio)
        if post is not None:
            found["rede"] = (f"Certo para postar\n{post.width} × {post.height}", (post.width, post.height))
        if post is None or max(full) > max(post.width, post.height) * 1.1:
            found["cheio"] = (f"{'Maior' if post else 'Original'}\n{full[0]} × {full[1]}", full)
        for key, name, edge in (("medio", "Médio", 2048), ("leve", "Pequeno", 1080)):
            if max(full) > edge * 1.1 and post is None:
                less = edge / max(full)
                size = round(full[0] * less), round(full[1] * less)
                found[key] = (f"{name}\n{size[0]} × {size[1]}", size)
        return found

    def save_as(self, chosen: dict, size: tuple[int, int]) -> None:
        if not self.ready():
            return
        state, folder = self.state, reels_places.photos(self.studio.root)

        def work(report, progress):
            made = self.result(state, exact=chosen["tamanho"] == "rede")
            if chosen["tamanho"] in ("medio", "leve"):
                made = made.resize(size, Image.Resampling.LANCZOS)
            return engine.save(made, folder, chosen["tipo"] == "png", int(chosen["qualidade"]))
        self.begin("save", "Salvando a foto…", work)

    def use(self) -> None:
        if self.saved is None:
            return
        if self.studio.busy:
            self.status.set("Espere o Reel atual terminar para usar esta foto.")
            return
        if self.back is not None:
            self.studio.replace_photo(self.back, self.source, self.saved)
            self.back = None
        else:
            self.studio.add_paths([str(self.saved)])  # abre a aba Editar meus vídeos

    def open_folder(self) -> None:
        if self.saved is not None:
            self.studio.open(self.saved.parent)

    # -- trabalhos demorados -----------------------------------------------------
    def begin(self, kind: str, message: str, work) -> None:
        self.job, self.comparing = kind, False
        self.compare_button.configure(text="Antes e depois")
        self.status_label.configure(fg=theme.TEXT)
        self.status.set(message)
        self.progress.configure(value=0)
        if kind in ("enhance", "cut", "auto", "light", "many", "faces"):
            self.progress.pack(fill="x", pady=(self.studio.px(6), 0), before=self.actions)
        self.sync()
        events = self.events

        def run() -> None:
            try:
                result = work(lambda text: events.put(("report", str(text))), lambda value: events.put(("progress", value)))
            except Exception as error:
                events.put(("failed", (error, traceback.format_exc())))
            else:
                events.put(("done", result))

        Thread(target=run, daemon=kind != "save").start()

    def poll(self) -> None:
        if not self.window.winfo_exists():
            return
        try:
            while True:
                kind, value = self.events.get_nowait()
                if kind == "report":
                    self.status.set(value)
                elif kind == "progress":
                    self.progress.configure(value=value * 100)
                else:
                    job, self.job, self.helper = self.job, None, None
                    self.progress.pack_forget()
                    if kind == "failed":
                        self.failed(job, *value)
                    else:
                        self.finished(job, value)
                    self.sync()
        except Empty:
            pass
        self.window.after(80, self.poll)

    def failed(self, job: str, error: Exception, detail: str) -> None:
        if str(error) == "Cancelado.":
            self.status.set("Cancelado. A foto continua como estava.")
        else:
            self.studio.history.append(detail)
            self.fail(str(error) if isinstance(error, (PhotoAIError, ValueError))
                      else "Não consegui concluir. Confira o espaço no disco e tente de novo.")
        self.load_controls()

    def finished(self, job: str, value) -> None:
        if job == "open":
            path, (photo, cut) = value
            self.opened(path, photo, cut)
        elif job == "layers":
            self.layers_came(value[0], *value[1])
        elif job in ("resume", "received"):
            code, (path, photo, cut, state, done) = value[:2]
            self.opened(path, photo, cut)
            self.state, self.draft, self.dirty = state, code, not done
            self.load_controls()
            self.status.set("Aqui está, do jeito que você deixou." if job == "resume" else
                            "Aqui está a edição que mandaram. Clique em Antes e depois para comparar.")
            if job == "received":
                self.keep_soon()
                if value[2]:
                    messagebox.showinfo("Recado de quem mandou", value[2], parent=self.window)
            elif self.send_next == code:
                self.window.after_idle(self.send)
            self.send_next = None
        elif job == "send":
            self.sent(value)
        elif job == "save":
            self.saved, self.dirty, self.last_edits = value, False, self.state.edits
            self.keep_soon()
            self.status.set(f"Salva em {reels_places.said(self.studio.root, value)}: {value.name}")
        elif job == "enhance":
            before = self.state.base.size
            self.change(value, "qualidade")
            after = value.base.size
            self.status.set("Pronto, mais nítida." if before == after else
                            f"Pronto: de {before[0]} × {before[1]} para {after[0]} × {after[1]}.")
        elif job == "cut":
            self.change(value, "recorte")
            self.load_controls()
            amount = self.doubt_count(value)
            self.status.set("Pessoa separada do fundo. Agora escolha o filtro ou mexa nas cores." if value.edits.area != "tudo" and not value.background.kind else
                            "Fundo recortado e conferido." if not amount else
                            "Fundo recortado. Confira a parte marcada de vermelho." if amount == 1 else
                            f"Fundo recortado. Confira as {amount} partes marcadas de vermelho.")

        elif job == "auto":
            self.change(value, "ia")
            self.last_change, self.picked = ("", 0.0), len(value.edits.lights) - 1
            self.load_controls()
            self.status.set("Editada. Clique em Antes e depois para comparar.")
        elif job == "faces":
            self.faces_found(value)
        elif job == "light":
            self.change(value, "luz ia")
            self.last_change, self.picked = ("", 0.0), len(value.edits.lights) - 1 if value.edits.lights else -1
            self.load_controls()
            self.status.set("Luz colocada. Clique num ponto para mudar." if value.edits.lights else
                            "A luz desta foto já está boa. Se quiser, clique na foto e ponha uma.")
        elif job == "many":
            saved, wrong, total = value
            if not saved:
                self.fail("Nenhuma foto foi salva." + (f" Não consegui abrir {wrong[0]}." if wrong else ""))
                return
            text = f"Pronto: {len(saved)} de {total} fotos salvas em {reels_places.said(self.studio.root, saved[0])}."
            self.status.set(text + (f" Não consegui: {', '.join(wrong[:3])}." if wrong else ""))
            self.studio.open(saved[0].parent)
        elif job == "filters":
            self.filters_came(*value)
        elif job == "teach":
            name, error = value
            self.draw_strip()
            if self.state is not None:
                self.change(replace(self.state, edits=replace(self.state.edits, filter=name, strength=100)), "filtro")
                self.load_controls()
            self.status.set(f"Filtro “{name}” copiado." if error < 5 else
                            f"Filtro “{name}” copiado, mas ficou só parecido. Tente com uma foto mais colorida.")
        elif job == "heal":
            self.change(value, "mancha")
            self.last_change = ("", 0.0)
            self.status.set("Mancha apagada. Se não gostar, clique em Desfazer.")

    def fail(self, message: str) -> None:
        self.status_label.configure(fg=theme.ERROR)
        self.status.set(f"⚠ Erro: {message}")

    def cancel(self) -> None:
        if self.helper is not None:
            self.helper.cancel()

    # -- IA -------------------------------------------------------------------------
    def enhance(self, times: int) -> None:
        if not self.ready():
            return
        state = self.state
        if times > 1 and max(state.base.size) >= 4000:
            self.status.set("Esta foto já está no maior tamanho. Use Nitidez.")
            return
        quick = self.way.get() == "rapido"
        helper = Helper(self.studio.root)
        self.helper = None if quick else helper

        def work(report, progress):
            if quick:  # aumento comum: rápido, mas não inventa detalhe
                scale = min(times, 4096 / max(state.base.size))
                made = state.base.resize(tuple(round(side * scale) for side in state.base.size), Image.Resampling.LANCZOS)
                made = made.filter(ImageFilter.UnsharpMask(1.2 * max(1, scale / 1.5), 70, 2))
            else:
                made = helper.enhance(state.base, times, progress)
            # Confere se a IA manteve a foto: reduzidas, as duas têm de ser quase iguais.
            small = [item.resize((96, 96), Image.Resampling.BOX) for item in (state.base, made)]
            if max(ImageStat.Stat(ImageChops.difference(*small)).mean) > 9:
                raise PhotoAIError("A IA mudou demais esta foto, então mantive a sua.")
            cut = doubts = None
            if state.cut is not None:
                old = state.cut.resize(made.size, Image.Resampling.LANCZOS)
                solid = old.getchannel("A").filter(ImageFilter.MinFilter(5)).point(lambda value: 255 if value > 250 else 0)
                cut = Image.composite(made.convert("RGBA"), old, solid)
                cut.putalpha(old.getchannel("A"))
                doubts = state.doubts and state.doubts.resize(made.size, Image.Resampling.NEAREST)
            return replace(state, base=made, cut=cut, doubts=doubts)

        self.begin("enhance", "Melhorando a qualidade…" if quick else
                   "Melhorando a qualidade… Pode levar alguns minutos em foto grande.", work)

    def look(self, state: State, helper: Helper, report, progress):
        """A IA acha os rostos e a pessoa. Devolve os rostos e o estado com o recorte guardado."""
        report("Olhando a foto e procurando rostos…")
        faces = helper.faces(state.base)
        progress(.15)
        if state.cut is None and free_memory() > CUTOUT_NEEDS:
            report("Separando a pessoa do fundo… Leva cerca de 1 minuto.")
            cut, doubts = helper.cutout(state.base, lambda value: progress(.15 + .8 * value))
            if ImageStat.Stat(cut.getchannel("A")).mean[0] / 255 > .004:
                state = replace(state, cut=cut, doubts=doubts)
        return faces, state

    def auto_edit(self) -> None:
        if not self.ready():
            return
        state, helper = self.state, Helper(self.studio.root)
        self.helper = helper

        def work(report, progress):
            faces, seen = self.look(state, helper, report, progress)
            report("Escolhendo os ajustes…")
            plan = auto.read(seen.base, seen.cut.getchannel("A") if seen.cut else None, faces)
            seen = replace(seen, plan=plan, power=100)
            if plan.angle and not seen.edits.angle and not seen.edits.turns and not seen.edits.flip:
                seen = replace(seen, edits=replace(seen.edits, angle=round(plan.angle, 1)))
            return self.planned(seen)

        self.begin("auto", "Olhando a foto…", work)

    def pick_many(self) -> None:
        if self.job is not None:
            return
        same = self.many_way.get() == "igual"
        if same and self.state is None:
            self.fail("Abra e edite uma foto primeiro. As outras vão ficar iguais a ela.")
            return
        names = filedialog.askopenfilenames(parent=self.window, title="Escolha as fotos", filetypes=PHOTO_TYPES)
        if names:
            self.edit_many([Path(name) for name in names], same)

    def edit_many(self, paths: list[Path], same: bool) -> None:
        # Luz e centro do corte são desta foto; nas outras, cairiam no lugar errado.
        model = replace(self.state.edits, lights=(), x=.5, y=.5, turns=0, flip=False, angle=0.0, lean=0, side=0, area="tudo") if same else None
        style, folder = self.state.style if self.state is not None else "natural", reels_places.photos(self.studio.root)
        helper = self.helper = Helper(self.studio.root)
        from reels_save_window import last
        chosen = last(self.studio.root, "foto")  # as mesmas escolhas da última foto salva
        png, quality = chosen.get("tipo") == "png", int(chosen.get("qualidade", 95))

        def work(report, progress):
            saved, wrong = [], []
            for number, path in enumerate(paths):
                if helper.cancelled:
                    break
                report(f"Editando a foto {number + 1} de {len(paths)}…")
                try:
                    photo, cut = read_with_alpha(path)
                    edits = model
                    if edits is None:  # sem recorte: rápido e leve, bom para muitas fotos
                        edits = auto.styled(auto.read(photo, None, helper.faces(photo)), style, 100)
                    source = cut or photo
                    made = engine.render(engine.shine(source, edits.lights), engine.settle(edits, *photo.size), exact=True)
                    saved.append(engine.save(made, folder, png, quality))
                except (PhotoAIError, ValueError, OSError):
                    if not helper.cancelled:
                        wrong.append(path.name)
                progress((number + 1) / len(paths))
            return saved, wrong, len(paths)

        self.begin("many", "Editando as fotos…", work)

    def plain_tone(self) -> None:
        """Zera os controles de luz e cor, sem mexer no resto."""
        if self.ready():
            self.set_edits("zerar", **{name: 0 for items in SLIDERS.values() for name, *_rest in items})
            self.last_change = ("", 0.0)
            self.load_controls()

    def auto_tone(self) -> None:
        """O "Automático" dos ajustes: mede a foto e acerta os controles na hora, sem IA."""
        if not self.ready():
            return
        state = self.state
        plan = auto.read(state.base, state.cut.getchannel("A") if state.cut else None, [])
        self.set_edits("automático", **{name: getattr(plan.edits, name) for items in SLIDERS.values() for name, *_rest in items if name in auto.NUMBERS})
        self.last_change = ("", 0.0)
        self.load_controls()
        self.status.set("Luz e cores acertadas. Se quiser, mexa nos controles." if self.state.edits != state.edits else
                        "A luz e as cores já estão boas.")

    def auto_light(self) -> None:
        if not self.ready():
            return
        state, helper = self.state, Helper(self.studio.root)
        self.helper = helper

        def work(report, progress):
            faces, seen = self.look(state, helper, report, progress)
            plan = auto.read(seen.base, seen.cut.getchannel("A") if seen.cut else None, faces)
            return replace(seen, edits=replace(seen.edits, lights=plan.edits.lights))

        self.begin("light", "Olhando a foto…", work)

    def place_area(self) -> None:
        """Filtro e ajustes só na pessoa ou só no fundo."""
        where = self.area.get()
        if not self.ready():
            self.load_controls()
        elif where == "tudo" or self.state.cut is not None:
            self.change(replace(self.state, edits=self.state.edits.turn_to(where)), "area")
            self.load_controls()
            if where != "tudo":
                self.status.set("Mexendo só na pessoa. O fundo guarda os ajustes dele." if where == "pessoa" else "Mexendo só no fundo. A pessoa guarda os ajustes dela.")
        else:
            state, helper = self.state, Helper(self.studio.root)
            self.helper = helper

            def work(report, progress):
                cut, doubts = helper.cutout(state.base, progress)
                if ImageStat.Stat(cut.getchannel("A")).mean[0] / 255 < .004:
                    raise PhotoAIError("Não encontrei uma pessoa ou objeto separado do fundo nesta foto.")
                return replace(state, cut=cut, doubts=doubts, edits=state.edits.turn_to(where))

            self.begin("cut", "Achando a pessoa na foto… Leva cerca de 1 minuto.", work)

    def place_light(self) -> None:
        """Luz só na pessoa ou só no fundo precisa saber onde está a pessoa."""
        where = self.light_place.get()
        if not self.ready():
            self.load_controls()
        elif where == "tudo" or self.state.cut is not None:
            self.set_light("lugar", where=where)
        else:
            state, helper, picked = self.state, Helper(self.studio.root), self.picked
            self.helper = helper

            def work(report, progress):
                cut, doubts = helper.cutout(state.base, progress)
                if ImageStat.Stat(cut.getchannel("A")).mean[0] / 255 < .004:
                    raise PhotoAIError("Não encontrei uma pessoa ou objeto separado do fundo nesta foto.")
                lights = list(state.edits.lights)
                lights[picked] = replace(lights[picked], where=where)
                return replace(state, cut=cut, doubts=doubts, edits=replace(state.edits, lights=tuple(lights)))

            self.begin("cut", "Achando a pessoa na foto… Leva cerca de 1 minuto.", work)

    def heal(self, stroke: dict) -> None:
        state, helper = self.state, Helper(self.studio.root)
        mask = self.stroke_mask(state.base.size, stroke).point(lambda value: 255 if value > 90 else 0)
        if ImageStat.Stat(mask).mean[0] / 255 > .06:
            self.fail("Essa área é grande demais. Use em manchas pequenas, uma de cada vez.")
            self.request()
            return

        def work(report, progress):
            made = helper.heal(state.base, mask)
            around = mask.filter(ImageFilter.MaxFilter(9))
            return replace(state, base=made, cut=state.cut and patch_cut(state.cut, made, around))

        self.begin("heal", "Apagando a mancha…", work)

    def cut_again(self) -> None:
        if self.ready():
            state = replace(self.state, cut=None, doubts=None)
            if state.background.kind:
                self.start_cut(state, state.background)

    # -- filtros copiados ------------------------------------------------------------
    def teach(self) -> None:
        if self.job is not None:
            return
        names = []
        for title in ("1 de 2: a foto SEM filtro", "2 de 2: a mesma foto COM o filtro"):
            name = filedialog.askopenfilename(parent=self.window, title=title, filetypes=PHOTO_TYPES)
            if not name:
                return
            names.append(Path(name))
        name = reels_sheet.ask("Copiar um filtro", "Nome do filtro novo:", parent=self.window)
        if name:
            self.learn(*names, name)

    def learn(self, before: Path, after: Path, name: str) -> None:
        folder = self.studio.root / "Filtros"
        self.begin("teach", "Comparando as duas fotos…", lambda report, progress: (
            " ".join(name.split()), engine.learn(read_photo(before), read_photo(after), name, folder)))

    def forget(self) -> None:
        name = self.state.edits.filter if self.ready() else "Original"
        if name in engine.BUILT_IN or not messagebox.askyesno(
                "Apagar filtro", f"Apagar o filtro “{name}”? Você teria que copiar de novo.", parent=self.window):
            return
        clean = lambda state: (replace(state, edits=replace(state.edits, filter="Original"))
                               if state.edits.filter == name else state)
        self.state, self.past, self.future = clean(self.state), [*map(clean, self.past)], [*map(clean, self.future)]
        engine.forget(name, self.studio.root / "Filtros")
        self.load_controls()
        self.last_look = None
        self.sync()
        self.draw_strip()
        self.request()
        self.status.set(f"Filtro “{name}” apagado.")

    def pick_background(self) -> None:
        kind = self.kind.get()
        if not self.ready():
            self.load_controls()
            return
        background = replace(self.state.background, kind=kind)
        if kind == "foto" and background.picture is None:
            path = self.ask_picture()
            if path is None:
                self.load_controls()
                return
            background = replace(background, picture=path)
        if not kind or self.state.cut is not None:
            self.change(replace(self.state, background=background), "fundo")
            return
        self.start_cut(self.state, background)

    def start_cut(self, state: State, background: Background) -> None:
        if self.cut_way.get() == "mao":  # começa com tudo aparecendo; a pessoa apaga o que não quer
            self.tool.set("varinha")
            self.change(replace(state, background=background, cut=state.base.convert("RGBA"), doubts=None), "recorte")
            self.load_controls()
            self.status.set("Clique no fundo com a Varinha e acerte o resto com Apagar e Devolver.")
            return
        helper = self.helper = Helper(self.studio.root)
        if self.tool.get() == "varinha":
            self.tool.set("clicar")

        def work(report, progress):
            cut, doubts = helper.cutout(state.base, progress)
            level = ImageStat.Stat(cut.getchannel("A")).mean[0] / 255
            if level < .004:
                raise PhotoAIError("Não encontrei uma pessoa ou objeto separado do fundo nesta foto.")
            return replace(state, background=background, cut=cut, doubts=doubts)

        self.begin("cut", "Separando do fundo e conferindo o recorte… Leva cerca de 1 minuto.", work)

    def ask_picture(self) -> Path | None:
        name = filedialog.askopenfilename(parent=self.window, title="Escolha a foto do fundo", filetypes=PHOTO_TYPES)
        if not name:
            return None
        try:
            self.picture(Path(name))
        except ValueError as error:
            self.fail(str(error))
            return None
        return Path(name)

    def choose_picture(self) -> None:
        if self.ready():
            path = self.ask_picture()
            if path is not None:
                self.set_background("foto", picture=path)

    def doubt_count(self, state: State) -> int:
        return state.doubts.getextrema()[1] if state.doubts is not None else 0

    # -- mouse na foto ------------------------------------------------------------------
    def retouching(self) -> bool:
        """Na aba do fundo a foto aparece inteira, para conferir e pintar o recorte."""
        return (self.tab.get() == "fundo" and self.state is not None and self.state.cut is not None
                and bool(self.state.background.kind))

    def spot(self, event) -> tuple[float, float]:
        left, top, width, height = self.shown_box
        return (event.x - left) / width, (event.y - top) / height

    def grab(self, event) -> None:
        if self.state is not None and self.near > 1:
            self.drag = (event.x, event.y, self.aim, "vista")

    def closer(self, times: float, at: tuple[int, int] | None = None) -> None:
        """Aproxima ou afasta a vista, sem mudar a foto. O ponto debaixo do mouse fica no lugar; 0 mostra tudo."""
        if self.state is None:
            return
        left, top, width, height = self.shown_box
        across, down = self.view.winfo_width(), self.view.winfo_height()
        spot = at or (across / 2, down / 2)
        near = min(CLOSEST, max(1.0, self.near * times)) if times else 1.0
        near = 1.0 if near < 1.05 else near
        grow = near / self.near
        self.aim = ((across / 2 - spot[0]) / (width * grow) + (spot[0] - left) / width,
                     (down / 2 - spot[1]) / (height * grow) + (spot[1] - top) / height)
        self.near = near
        self.view.delete("pincel")
        self.request()

    def movable(self) -> bool:
        """Há foto escondida ou sobra para arrastar?"""
        edits = self.state.edits
        return (edits.ratio, edits.zoom, edits.angle) != ("original", 0, 0.0)

    def take(self, event, x: float, y: float) -> None:
        """Arrastar sem pegar nada: anda pela vista aproximada ou enquadra a foto no formato."""
        if self.near > 1 and self.tab.get() != "cortar":
            self.grab(event)
        elif self.movable():
            self.drag = (x, y, self.state, "quadro")
            self.last_change = ("", 0.0)

    def handles(self) -> tuple[list, tuple, tuple] | None:
        """Cantos de puxar, lugar de girar e meio, na tela. Valem para a foto (em Cortar) ou a figura escolhida."""
        if self.state is None or self.comparing:
            return None
        (left, top, width, height), state, inside = self.shown_box, self.state, self.studio.px(12)
        if self.tab.get() == "cortar":
            *corners, middle = [(left + x * width, top + y * height) for x, y in engine.photo_box(state.edits, *state.base.size)]
        elif self.tab.get() in ON_FIGURES and 0 <= self.figure < len(state.stickers):
            box = box_of(state.stickers[self.figure], (width, height))
            a, b, c, d = left + box[0] - 3, top + box[1] - 3, left + box[2] + 3, top + box[3] + 3
            corners, middle = [(a, b), (c, b), (c, d), (a, d)], ((a + c) / 2, (b + d) / 2)
            inside = 0
        else:
            return None
        # Canto fora do que aparece vem para a beirada, para sempre dar para pegar.
        low = max(left, 0) + inside, max(top, 0) + inside
        high = min(left + width, self.view.winfo_width()) - inside, min(top + height, self.view.winfo_height()) - inside
        near = lambda spot: (min(max(spot[0], low[0]), max(low[0], high[0])), min(max(spot[1], low[1]), max(low[1], high[1])))
        corners = [near(spot) for spot in corners]
        if inside:
            under = [sum(values) / 2 for values in zip(*corners[2:4])]  # meio do lado de baixo, um pouco para dentro
            into = self.studio.px(18) / max(1.0, math.dist(under, middle))
            turn = near((under[0] + (middle[0] - under[0]) * into, under[1] + (middle[1] - under[1]) * into))
        else:
            under = max(y for _x, y in corners) + self.studio.px(20)
            turn = (middle[0], under if under < self.view.winfo_height() - self.studio.px(12) else min(y for _x, y in corners) - self.studio.px(20))
        return corners, turn, middle

    def draw_handles(self) -> None:
        found = self.handles()
        if found is None:
            return
        corners, turn, _middle = found
        view, dot, ring = self.view, self.studio.px(6), self.studio.px(12)
        if self.tab.get() == "cortar":
            left, top, width, height = self.shown_box
            points = [value for x, y in engine.photo_box(self.state.edits, *self.state.base.size)[:4] for value in (left + x * width, top + y * height)]
            view.create_polygon(points, fill="", outline="white", dash=(4, 4), tags="marca")
        for x, y in corners:
            view.create_oval(x - dot, y - dot, x + dot, y + dot, fill="white", outline="#1c1c20", tags="marca")
        view.create_oval(turn[0] - ring, turn[1] - ring, turn[0] + ring, turn[1] + ring, fill="white", outline="#1c1c20", tags="marca")
        view.create_text(*turn, text="↻", fill="#1c1c20", font=theme.BOLD, tags="marca")

    def handle_at(self, event) -> str:
        """O que o mouse pega ali: "canto0" a "canto3", "giro" ou nada."""
        found, reach = self.handles(), self.studio.px(13)
        if found is None:
            return ""
        if math.dist(found[1], (event.x, event.y)) <= reach:
            return "giro"
        away = [math.dist(spot, (event.x, event.y)) for spot in found[0]]
        return f"canto{away.index(min(away))}" if min(away) <= reach else ""

    def pull(self, event) -> None:
        """Puxar um canto ou a alça de girar."""
        start, middle, state, what = self.drag
        figure = self.tab.get() in ON_FIGURES
        if what == "canto":
            times = math.dist((event.x, event.y), middle) / max(8.0, math.dist(start, middle))
            if figure:
                size = min(100, max(5, round(state.stickers[self.figure].size * times)))
                self.set_figure("tamanho", size=size)
            else:
                made = engine.resized(state.edits, *state.base.size, times)
                self.set_edits("zoom", zoom=made.zoom, x=made.x, y=made.y)
        else:
            turned = math.degrees(math.atan2(event.y - middle[1], event.x - middle[0]) - math.atan2(start[1] - middle[1], start[0] - middle[0]))
            turned = (turned + 180) % 360 - 180
            if figure:
                angle = (round(state.stickers[self.figure].turn + turned) + 180) % 360 - 180
                self.set_figure("girar", turn=0 if abs(angle) < 3 else angle)
            else:
                made = engine.rotated(state.edits, turned)
                self.set_edits("endireitar", angle=made.angle, turns=made.turns, x=made.x, y=made.y)
        self.load_controls()

    def press(self, event) -> None:
        if not self.ready():
            return
        self.view.focus_set()
        x, y = self.spot(event)
        if self.comparing:
            self.drag = (x, y, self.state, "antes")
            self.move(event)
            return
        held = self.handle_at(event)
        if held:
            self.last_change = ("", 0.0)
            self.drag = ((event.x, event.y), self.handles()[2], self.state, held.rstrip("0123"))
            return
        tab = self.tab.get()
        if tab == "retocar":
            if not (0 <= x < 1 and 0 <= y < 1):
                return
            if self.retouch.get() == "mancha":
                self.stroke = {"points": [(x, y)], "back": False}
                self.request()
            else:
                self.pick_light(x, y)
        elif self.retouching():
            if self.tool.get() == "varinha":
                self.wand(x, y)
                return
            if self.tool.get() == "clicar":
                self.toggle_doubt(x, y)
                return
            self.stroke = {"points": [(x, y)], "back": self.tool.get() == "devolver"}
            self.paint_stroke()
        elif tab in ON_FIGURES:
            _left, _top, width, height = self.shown_box
            found = touched(self.state.stickers, (x * width, y * height), (width, height))
            self.figure = -1 if found is None else found
            self.last_change = ("", 0.0)
            if found is not None:
                self.drag = (x, y, self.state, "figura")
            else:
                self.take(event, x, y)
            self.load_controls()
            self.sync()
            self.request()
        elif tab == "texto" and self.state.text.content.strip():
            self.drag = (x, y, self.state, "texto")
            self.last_change = ("", 0.0)
        else:
            self.take(event, x, y)

    def move(self, event) -> None:
        self.hover(event)
        if self.drag is not None and self.drag[3] == "vista":
            start_x, start_y, look, _what = self.drag
            self.aim = look[0] - (event.x - start_x) / self.shown_box[2], look[1] - (event.y - start_y) / self.shown_box[3]
            self.request()
            return
        if not self.ready():
            return
        x, y = self.spot(event)
        if self.drag is not None and self.drag[3] == "antes":
            self.divide = min(max(x, 0), 1)
            self.request()
            return
        if self.stroke is not None:
            self.stroke["points"].append((x, y))
            self.paint_stroke()
        elif self.drag is not None and self.drag[3] in ("canto", "giro"):
            self.pull(event)
        elif self.drag is not None:
            start_x, start_y, state, what = self.drag
            if what == "luz":
                light = state.edits.lights[self.picked]
                self.set_light("lugar", x=min(max(light.x + x - start_x, 0), 1), y=min(max(light.y + y - start_y, 0), 1))
                return
            if what == "figura":
                item = state.stickers[self.figure]
                self.set_figure("lugar", x=min(max(item.x + x - start_x, 0), 1), y=min(max(item.y + y - start_y, 0), 1))
                return
            if what == "texto":
                self.set_text("lugar", x=min(max(state.text.x + x - start_x, 0), 1), y=min(max(state.text.y + y - start_y, 0), 1))
                return
            edits, (width, height) = state.edits, state.base.size
            if edits.turns % 2:
                width, height = height, width
            wide, tall = engine.crop_size(width, height, edits)
            right, down = (x - start_x) * wide, (y - start_y) * tall
            turn = math.radians(edits.angle)
            self.set_edits("arrastar", x=edits.x - (right * math.cos(turn) + down * math.sin(turn)) / width,
                           y=edits.y - (down * math.cos(turn) - right * math.sin(turn)) / height)

    def release_mouse(self, _event) -> None:
        self.drag = None
        stroke, self.stroke = self.stroke, None
        if stroke is None or not self.ready():
            return
        if self.tab.get() == "retocar":
            self.heal(stroke)
            return
        state = self.state
        cut = touch(state.base, state.cut, self.stroke_mask(state.base.size, stroke), stroke["back"])
        self.last_change = ("", 0.0)
        self.change(replace(state, cut=cut), "pincel")

    def pick_light(self, x: float, y: float) -> None:
        """Escolhe a luz em que a pessoa clicou, ou põe uma nova ali."""
        lights, (width, height) = self.state.edits.lights, self.shown_box[2:]
        away = [((light.x - x) * width) ** 2 + ((light.y - y) * height) ** 2 for light in lights]
        self.last_change = ("", 0.0)
        if away and min(away) < self.studio.px(16) ** 2:
            self.picked = away.index(min(away))
        elif len(lights) >= 12:
            self.status.set("Já são 12 luzes. Tire uma para pôr outra.")
            return
        else:
            self.picked = len(lights)
            self.set_edits("luz nova", lights=(*lights, Light(x, y)))
            self.status.set("Luz colocada. Acerte a força e o tamanho ao lado.")
        self.load_controls()
        self.sync()
        self.request()
        self.drag = (x, y, self.state, "luz")

    def wand(self, x: float, y: float) -> None:
        """Apaga do recorte a área de cor parecida ligada ao ponto clicado."""
        state = self.state
        if not (0 <= x < 1 and 0 <= y < 1):
            return
        small = self.small(state.base).filter(ImageFilter.GaussianBlur(1))
        where = same_color(small, (int(x * small.width), int(y * small.height)), self.wand_reach())
        where = Image.fromarray(where.astype(np.uint8) * 255)
        where = where.filter(ImageFilter.MaxFilter(3)).resize(state.base.size, Image.Resampling.BICUBIC)
        self.last_change = ("", 0.0)
        self.change(replace(state, cut=touch(state.base, state.cut, where, False)), "varinha")
        self.status.set("Apagado. Tirou demais? Desfaça e diminua o alcance. Tirou pouco? Clique de novo ao lado.")

    def wand_reach(self) -> int:
        return 12 + round(float(self.brush.get()) * 3)

    def leave(self) -> None:
        self.wand_at = None
        self.view.delete("pincel")

    def wand_soon(self) -> None:
        if self.wand_due is None and self.wand_at is not None:
            self.wand_due = self.window.after(15, self.show_wand)

    def show_wand(self) -> None:
        """Pinta de vermelho, em cima da foto, o que a Varinha vai apagar se a pessoa clicar ali."""
        self.wand_due = None
        self.view.delete("varinha")
        if self.wand_at is None or not self.ready() or not self.retouching() or self.tool.get() != "varinha" or self.comparing:
            return
        left, top, width, height = self.shown_box
        x, y = (self.wand_at[0] - left) / width, (self.wand_at[1] - top) / height
        if not (0 <= x < 1 and 0 <= y < 1):
            return
        found = self.cache.get(("varinha",))
        if found is None or found[0] is not self.state.base:
            tiny = shrink(self.small(self.state.base), 480).filter(ImageFilter.GaussianBlur(.6))
            self.cache[("varinha",)] = found = (self.state.base, tiny)
        tiny = found[1]
        area = Image.fromarray(same_color(tiny, (int(x * tiny.width), int(y * tiny.height)), self.wand_reach()).astype(np.uint8) * 255)
        area = ImageChops.multiply(area, self.small(self.state.cut).getchannel("A").resize(tiny.size))  # o que já saiu não conta
        begin = max(0, -left), max(0, -top)
        end = min(width, self.view.winfo_width() - left), min(height, self.view.winfo_height() - top)
        size = max(1, end[0] - begin[0]), max(1, end[1] - begin[1])
        across, down = tiny.width / width, tiny.height / height
        area = area.resize(size, Image.Resampling.BILINEAR, box=(begin[0] * across, begin[1] * down, end[0] * across, end[1] * down))
        area = area.point(lambda value: 255 if value > 127 else 0)
        edge = ImageChops.subtract(area.filter(ImageFilter.MaxFilter(5)), area)
        shade = Image.new("RGBA", size, "#ff2d2d")
        shade.putalpha(area.point(lambda value: value // 2))
        shade.paste("#ffffff", mask=edge)
        self.wand_photo = ImageTk.PhotoImage(shade, master=self.window)
        self.view.create_image(left + begin[0], top + begin[1], anchor="nw", image=self.wand_photo, tags=("pincel", "varinha"))
        ring = self.studio.px(5)
        for color, more in (("black", 1), ("white", 0)):
            self.view.create_oval(self.wand_at[0] - ring - more, self.wand_at[1] - ring - more, self.wand_at[0] + ring + more,
                                  self.wand_at[1] + ring + more, outline=color, width=2 - more, tags=("pincel", "varinha"))

    def gone(self, image: Image.Image, state: State) -> Image.Image:
        """O que já saiu do recorte aparece avermelhado, para a pessoa ver onde devolver ou o que falta apagar."""
        small = self.small(state.base)
        cut = self.small(state.cut)
        if self.stroke is not None:
            cut = touch(small, cut, self.stroke_mask(small.size, self.stroke), self.stroke["back"])
        found = self.cache.get(("saiu",))
        if found is None or found[0] is not state.base or found[1].size != image.size:
            red = Image.blend(small, Image.new("RGB", small.size, "#ff2d2d"), .5).resize(image.size, Image.Resampling.BILINEAR)
            self.cache[("saiu",)] = found = (state.base, red)
        return Image.composite(image.convert("RGB"), found[1], cut.getchannel("A").resize(image.size, Image.Resampling.BILINEAR))

    def wheel(self, event) -> str:
        over = -1
        if self.ready() and self.tab.get() in ON_FIGURES:
            found = touched(self.state.stickers, tuple(a * b for a, b in zip(self.spot(event), self.shown_box[2:])), self.shown_box[2:])
            over = -1 if found is None else found
        if self.ready() and self.tab.get() == "cortar" and not event.state & 4:
            zoom = min(100, max(-100, self.state.edits.zoom + (6 if event.delta > 0 else -6)))
            self.set_edits("zoom", zoom=zoom)
            self.load_controls()
        elif over >= 0 and over == self.figure and not event.state & 4:
            size = self.state.stickers[self.figure].size
            self.set_figure("tamanho", size=min(100, max(5, size + (3 if event.delta > 0 else -3))))
            self.load_controls()
        else:
            self.closer(1.25 if event.delta > 0 else .8, (event.x, event.y))
        return "break"

    def hover(self, event) -> None:
        self.wand_at = None
        wand = self.ready() and self.retouching() and self.tool.get() == "varinha" and not self.comparing
        for item in self.view.find_withtag("pincel"):  # a marca da Varinha fica até a nova ficar pronta, para não piscar
            if not wand or "varinha" not in self.view.gettags(item):
                self.view.delete(item)
        spots = self.tab.get() == "retocar" and self.retouch.get() == "mancha"
        tools = self.tab.get() == "retocar" or self.state is not None and self.retouching()
        if self.comparing:
            self.view.configure(cursor="sb_h_double_arrow")
            return
        held = self.drag[3] if self.drag is not None else self.handle_at(event) if self.ready() else ""
        self.view.configure(cursor="exchange" if held == "giro" else "sizing" if held == "canto" else
                            "size_nw_se" if held in ("canto0", "canto2") else "size_ne_sw" if held else "fleur" if self.state is not None and not tools and (self.near > 1 or self.movable()) else "")
        if wand:
            self.view.configure(cursor="crosshair")
            self.wand_at = event.x, event.y
            self.wand_soon()
        if self.ready() and (spots or self.retouching() and self.tool.get() in ("devolver", "apagar")):
            radius = self.brush_radius() * max(self.shown_box[2:])
            self.view.create_oval(event.x - radius, event.y - radius, event.x + radius, event.y + radius,
                                  outline="#51cf66" if spots or self.tool.get() == "devolver" else "#ff4d4d", width=2, tags="pincel")

    def brush_radius(self) -> float:
        """Raio em fração do lado maior."""
        if self.tab.get() == "retocar":
            return .002 + float(self.spot_size.get()) / 100 * .2
        return .0015 + float(self.brush.get()) / 100 * .22

    def stroke_mask(self, size: tuple[int, int], stroke: dict) -> Image.Image:
        width, height = size
        radius = max(1.0, self.brush_radius() * max(size))
        mask = Image.new("L", size)
        draw = ImageDraw.Draw(mask)
        points = [(x * width, y * height) for x, y in stroke["points"]]
        if len(points) > 1:
            draw.line(points, fill=255, width=round(radius * 2), joint="curve")
        for x, y in points:
            draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=255)
        return mask.filter(ImageFilter.GaussianBlur(max(.6, radius * .08)))

    def paint_stroke(self) -> None:
        self.request()

    def toggle_doubt(self, x: float, y: float) -> None:
        state = self.state
        if state.doubts is None or not (0 <= x < 1 and 0 <= y < 1):
            return
        number = state.doubts.getpixel((int(x * state.doubts.width), int(y * state.doubts.height)))
        if not number:
            self.status.set("Clique numa parte marcada de vermelho, ou use Devolver e Apagar para pintar.")
            return
        where = state.doubts.point(lambda value: 255 if value == number else 0)
        back = ImageStat.Stat(state.cut.getchannel("A"), where).mean[0] < 128
        self.last_change = ("", 0.0)
        self.change(replace(state, cut=touch(state.base, state.cut, where.filter(ImageFilter.GaussianBlur(1)), back)), "parte")
        self.status.set("Parte devolvida." if back else "Parte tirada. Clique de novo para devolver.")

    # -- desenho --------------------------------------------------------------------------
    def small(self, image: Image.Image) -> Image.Image:
        """Versão reduzida para a prévia; guarda só as últimas."""
        key = ("pequena", id(image))
        if key not in self.cache or self.cache[key][0] is not image:
            self.cache[key] = (image, shrink(image))
            stale = [name for name in self.cache if name[0] == "pequena"][:-6]
            for name in stale:
                del self.cache[name]
        return self.cache[key][1]

    def source_small(self, state: State) -> Image.Image:
        found = self.cache.get(("fonte",))
        wanted = (state.base, state.cut, state.background)
        if found is None or found[0][0] is not wanted[0] or found[0][1] is not wanted[1] or found[0][2] != wanted[2]:
            cut = self.small(state.cut) if state.cut is not None else None
            made = engine.compose(self.small(state.base), cut, state.background, self.picture(state.background.picture))
            self.cache[("fonte",)] = found = (wanted, made)
            self.strip_pending = self.strip_pending or self.window.after(120, self.draw_strip)
        return found[1]

    def request(self) -> None:
        """Junta pedidos seguidos num desenho só."""
        if self.pending is None and self.window.winfo_exists():
            self.pending = self.window.after(12, self.paint)

    def paint(self) -> None:
        self.pending = None
        view, state = self.view, self.state
        width, height = view.winfo_width(), view.winfo_height()
        view.delete("foto", "marca", "convite")
        if state is None:
            self.lens.place_forget()
        elif not self.lens.winfo_manager():
            self.lens.place(relx=1, rely=1, x=-self.studio.px(8), y=-self.studio.px(8), anchor="se")
        self.near_text.set(f"{round(self.near * 100)}%")
        if width < 40 or height < 40:
            return
        if state is None:
            view.create_text(width / 2, height / 2, text="Escolha, arraste ou cole uma foto (Ctrl + V)", fill="#c9c9d1",
                             font=theme.BODY, tags="convite")
            return
        edits, text, stickers, border = state.edits, state.text, state.stickers, state.border
        source = self.source_small(state)
        if self.retouching() or self.tab.get() == "retocar":
            edits = replace(edits, **PLAIN, x=.5, y=.5)
            text, stickers, border = Text(), (), Border()
            if self.stroke is not None and self.retouching():  # enquanto pinta, mexe só na versão pequena
                base = self.small(state.base)
                cut = touch(base, self.small(state.cut), self.stroke_mask(base.size, self.stroke), self.stroke["back"])
                source = engine.compose(base, cut, state.background, self.picture(state.background.picture))
        plain = all(getattr(edits, name) == value for name, value in PLAIN.items())
        if edits.lights and not plain:  # as luzes valem na foto inteira, antes do corte
            source = self.lit(state, source)
        # Mexer só na cor não refaz o corte nem o tamanho.
        shape = (width, height, edits.ratio, edits.zoom, edits.x, edits.y, edits.turns, edits.flip, edits.angle, edits.fill, edits.lean, edits.side)
        found = self.cache.get(("moldura",))
        if found is None or found[0] is not source or found[1] != shape:
            image = engine.frame(source, edits)
            scale = min(width / image.width, height / image.height)
            image = image.resize((max(1, round(image.width * scale)), max(1, round(image.height * scale))),
                                 Image.Resampling.BILINEAR)
            self.cache[("moldura",)] = found = (source, shape, image)
        image = found[2]
        if edits.lights and plain:
            person = self.person(state, self.small)
            image = engine.shine(image, edits.lights, person and person.resize(image.size, Image.Resampling.BILINEAR))
        fit, person = image.size, None
        if edits.area != "tudo" and state.cut is not None:  # onde está a pessoa, já com o mesmo corte da foto
            found = self.cache.get(("mascara",))
            if found is None or found[0] is not state.cut or found[1] != (shape, fit):
                whole = self.small(state.cut).getchannel("A").convert("RGB")
                person = engine.frame(whole, replace(edits, fill="#000000")).convert("L").resize(fit, Image.Resampling.BILINEAR)
                self.cache[("mascara",)] = found = (state.cut, (shape, fit), person)
            person = found[2]
        image = self.close_up(state) or engine.render(image, replace(edits, **PLAIN), text, stickers=stickers, border=border, person=person)
        if self.stroke is not None and self.tab.get() == "retocar":
            image.paste("#51cf66", mask=self.stroke_mask(image.size, self.stroke).point(lambda value: value // 2))
        size = round(fit[0] * self.near), round(fit[1] * self.near)
        spot, look = [], []
        for room, length, middle in zip((width, height), size, self.aim):
            begin = (room - length) // 2 if length <= room else round(min(0, max(room - length, room / 2 - middle * length)))
            spot.append(begin)
            look.append(.5 if length <= room else (room / 2 - begin) / length)
        (left, top), self.aim = spot, tuple(look)
        self.shown_box = (left, top, *size)
        if self.retouching() and not self.comparing and self.stroke is None and self.doubt_count(state):
            image = self.mark_doubts(image, state.doubts)
        if self.retouching() and not self.comparing and self.tool.get() != "clicar" and self.show_gone.get():
            image = self.gone(image, state)
        if self.comparing:
            image = self.halves(image, edits)
        seen = max(0, -left), max(0, -top), min(size[0], width - left), min(size[1], height - top)
        if image.size != size or seen != (0, 0, *size):  # vista aproximada: só o pedaço que aparece
            across, down = image.width / size[0], image.height / size[1]
            image = image.resize((seen[2] - seen[0], seen[3] - seen[1]), Image.Resampling.BICUBIC,
                                 box=(seen[0] * across, seen[1] * down, seen[2] * across, seen[3] * down), reducing_gap=2.0)
        if image.mode == "RGBA":
            image = Image.composite(image, self.checkers(image.size), image.getchannel("A")).convert("RGB")
        self.shown_photo = ImageTk.PhotoImage(image, master=self.window)
        view.create_image(left + seen[0], top + seen[1], anchor="nw", image=self.shown_photo, tags="foto")
        if self.tab.get() == "retocar" and self.retouch.get() == "luz" and not self.comparing:
            self.draw_lights()
        if self.tab.get() in ON_FIGURES and not self.comparing and 0 <= self.figure < len(state.stickers):
            box = box_of(state.stickers[self.figure], size)
            view.create_rectangle(left + box[0] - 3, top + box[1] - 3, left + box[2] + 3, top + box[3] + 3, outline="white",
                                  dash=(4, 4), tags="marca")
        self.draw_handles()
        if self.comparing:
            self.draw_divide()
        view.tag_raise("pincel")
        self.wand_soon()

    def halves(self, image: Image.Image, edits: Edits) -> Image.Image:
        """A foto original à esquerda da linha, com o mesmo enquadramento, e a editada à direita."""
        original = self.original_cut or self.original
        source = original if self.near > 1 else self.small(original)
        shape = (image.size, image.mode, edits.ratio, edits.zoom, edits.x, edits.y, edits.turns, edits.flip, edits.angle, edits.fill,
                 edits.lean, edits.side)
        found = self.cache.get(("antes",))
        if found is None or found[0] is not source or found[1] != shape:
            before = engine.frame(source, edits).resize(image.size, Image.Resampling.BICUBIC, reducing_gap=2.0)
            if before.mode == "RGBA" and image.mode != "RGBA":
                before = Image.composite(before, self.checkers(before.size), before.getchannel("A"))
            self.cache[("antes",)] = found = (source, shape, before.convert(image.mode))
        made = image.copy()
        made.paste(found[2].crop((0, 0, round(image.width * self.divide), image.height)), (0, 0))
        return made

    def draw_divide(self) -> None:
        view, px, (left, top, width, height) = self.view, self.studio.px, self.shown_box
        across, down = view.winfo_width(), view.winfo_height()
        x, begin, end = left + width * self.divide, max(0, top), min(down, top + height)
        view.create_line(x, begin, x, end, fill="white", width=px(2), tags="marca")
        dot, middle = px(13), (begin + end) / 2
        view.create_oval(x - dot, middle - dot, x + dot, middle + dot, fill="white", outline="#1c1c20", tags="marca")
        view.create_text(x, middle, text="↔", fill="#1c1c20", font=theme.BOLD, tags="marca")
        for text, place, anchor in (("Antes", max(0, left) + px(10), "nw"), ("Depois", min(across, left + width) - px(10), "ne")):
            shown = view.create_text(place, begin + px(10), text=text, fill="white", font=theme.BOLD, anchor=anchor, tags="marca")
            box = view.bbox(shown)
            view.create_rectangle(box[0] - px(6), box[1] - px(3), box[2] + px(6), box[3] + px(3), fill="#1c1c20", outline="", tags="marca")
            view.tag_raise(shown)

    def close_up(self, state: State) -> Image.Image | None:
        """A foto em tamanho grande para a vista aproximada. Fica pronta em segundo plano, quando a pessoa para de mexer."""
        whole = self.retouching() or self.tab.get() == "retocar"
        if self.near <= 1:
            self.sharp = None  # devolve a memória
            return None
        if self.stroke is not None and self.tab.get() != "retocar":
            return None
        if self.sharp is not None and self.sharp[0] is state and self.sharp[1] == whole:
            return self.sharp[2].copy() if self.stroke is not None else self.sharp[2]
        if self.sharp_due is not None:
            self.window.after_cancel(self.sharp_due)
        self.sharp_due = self.window.after(260, lambda: self.sharpen(state, whole))
        return None

    def sharpen(self, state: State, whole: bool) -> None:
        self.sharp_due = None
        if self.near <= 1 or state is not self.state or self.job is not None:
            return
        if self.sharp_thread is not None:  # uma de cada vez
            self.sharp_due = self.window.after(120, lambda: self.sharpen(state, whole))
            return
        picture, box, edge = self.picture(state.background.picture), [], 1900 if reels_prefs.light(self.studio.root) else 3200

        def run() -> None:
            try:
                base, cut = shrink(state.base, edge), state.cut and shrink(state.cut, edge)
                source = engine.compose(base, cut, state.background, picture)
                person = cut.getchannel("A") if self.person(state) is not None else None
                source = engine.shine(source, state.edits.lights, person)
                if whole:
                    box.append(engine.render(source, replace(state.edits, lights=(), **PLAIN), person=person))
                else:
                    box.append(engine.render(source, state.edits, state.text, stickers=state.stickers, border=state.border,
                                             person=person))
            except Exception:  # sem a versão grande, continua a pequena
                box.append(None)

        def check() -> None:
            if not box:
                self.window.after(60, check)
                return
            self.sharp_thread = None
            if box[0] is not None and self.near > 1:
                self.sharp = (state, whole, box[0])
                if state is self.state:
                    self.request()

        self.sharp_thread = Thread(target=run, daemon=True)
        self.sharp_thread.start()
        self.window.after(60, check)

    def lit(self, state: State, source: Image.Image) -> Image.Image:
        found, person = self.cache.get(("luz",)), self.person(state, self.small)
        if found is None or found[0] is not source or found[1] != state.edits.lights or found[2] is not state.cut:
            made = engine.shine(source, state.edits.lights, person)
            self.cache[("luz",)] = found = (source, state.edits.lights, state.cut, made)
        return found[3]

    def draw_lights(self) -> None:
        """Bolinhas nos pontos de luz; na escolhida, também o alcance."""
        view, (left, top, width, height) = self.view, self.shown_box
        for index, light in enumerate(self.state.edits.lights):
            x, y, chosen = left + light.x * width, top + light.y * height, index == self.picked
            if chosen:
                reach = light.size * max(width, height)
                view.create_oval(x - reach, y - reach, x + reach, y + reach, outline="white", dash=(4, 4), tags="marca")
            dot = self.studio.px(9 if chosen else 7)
            view.create_oval(x - dot, y - dot, x + dot, y + dot, fill="#ffd43b" if light.power >= 0 else "#3b3b44",
                             outline=theme.ACCENT_MARK if chosen else "white", width=3 if chosen else 2, tags="marca")

    def checkers(self, size: tuple[int, int]) -> Image.Image:
        found = self.cache.get(("xadrez",))
        if found is None or found.size != size:
            step = self.studio.px(10)
            tile = Image.new("RGBA", (2 * step, 2 * step), "#e8e8ec")
            draw = ImageDraw.Draw(tile)
            draw.rectangle((0, 0, step - 1, step - 1), fill="#c4c4cc")
            draw.rectangle((step, step, 2 * step, 2 * step), fill="#c4c4cc")
            found = Image.new("RGBA", size)
            for x in range(0, size[0], 2 * step):
                for y in range(0, size[1], 2 * step):
                    found.paste(tile, (x, y))
            self.cache[("xadrez",)] = found
        return found

    def mark_doubts(self, image: Image.Image, doubts: Image.Image) -> Image.Image:
        area = doubts.resize(image.size, Image.Resampling.NEAREST).point(lambda value: 255 if value else 0)
        edge = ImageChops.subtract(area.filter(ImageFilter.MaxFilter(5)), area)
        image = image.convert("RGB")
        image.paste("#ff3b3b", mask=area.point(lambda value: 70 if value else 0))
        image.paste("#ff3b3b", mask=edge)
        return image

    def thumb(self) -> int:
        """Miniatura menor em janela baixa, para sobrar lugar para a foto."""
        return self.studio.px(42 if self.low else 66)

    def resized(self, event) -> None:
        low = event.height < self.studio.px(520)
        if event.widget is self.window and low != self.low:
            self.low = low
            self.strip.configure(height=self.thumb() + self.studio.px(24 if low else 32))
            self.draw_strip()

    def draw_strip(self) -> None:
        self.strip_pending = None
        strip, px = self.strip, self.studio.px
        strip.delete("all")
        if self.state is None:
            return
        size, gap = self.thumb(), px(8 if not self.low else 14)
        source = self.source_small(self.state)
        if source.mode == "RGBA":
            source = Image.composite(source, self.checkers(source.size), source.getchannel("A")).convert("RGB")
        square = ImageOps.fit(source, (size, size), Image.Resampling.LANCZOS, centering=(.5, .35))
        self.thumbs = []
        for index, name in enumerate(engine.in_order()):
            left = index * (size + gap) + 2
            picture = ImageTk.PhotoImage(engine.color(square, Edits(filter=name)), master=self.window)
            self.thumbs.append(picture)
            strip.create_image(left, 3, anchor="nw", image=picture)
            strip.create_text(left + size / 2, size + px(11 if self.low else 14), text=name, font=(theme.FONT, 8), fill=theme.TEXT,
                              width=size + gap)
        strip.configure(scrollregion=(0, 0, len(FILTERS) * (size + gap) + 4, size + px(24)))
        self.mark_filter()

    def mark_filter(self) -> None:
        self.strip.delete("escolhido")
        if self.state is not None:
            size, gap = self.thumb(), self.studio.px(14 if self.low else 8)
            left = [*engine.in_order(), self.state.edits.filter].index(self.state.edits.filter) * (size + gap) + 2
            self.strip.create_rectangle(left - 1, 2, left + size, size + 3, outline=theme.ACCENT_MARK, width=3, tags="escolhido")
            total = len(FILTERS) * (size + gap) + 4
            first, last = (part * total for part in self.strip.xview())
            if left < first or left + size > last:
                self.strip.xview_moveto((left - size) / total)

    def click_strip(self, event) -> None:
        if not self.ready():
            return
        step = self.thumb() + self.studio.px(14 if self.low else 8)
        index = int((self.strip.canvasx(event.x) - 2) // step)
        if 0 <= index < len(FILTERS):
            name = engine.in_order()[index]
            tip = FILTERS[name].get("like")
            self.set_edits("filtro", filter=name, strength=100)
            self.last_change = ("", 0.0)
            self.load_controls()
            self.status.set("Sem filtro." if not tip else f"Filtro {name}, no estilo {tip}." if name in engine.BUILT_IN else f"Filtro {name}, {tip}.")

    # -- botões e abas --------------------------------------------------------------------------
    def show_tab(self) -> None:
        self.show_row(self.panels, self.scroll)
        self.show_layers()
        self.view.delete("marca", "pincel")
        self.request()

    def sync(self) -> None:
        """Atualiza botões e grupos; sem nada novo para mostrar, não custa nada."""
        state = self.state
        self.show_layers()
        look = (self.job, self.last_edits is None, self.helper is not None, self.saved, self.back, bool(self.past), bool(self.future),
                state and (state.edits.filter, state.background.kind, state.cut is None, id(state.doubts), state.base.size,
                          state.plan, state.style, len(state.edits.lights), len(state.stickers)), self.retouch.get(), self.picked, self.figure)
        if look == self.last_look:
            return
        self.last_look = look
        ready, enabled = self.ready(), self.studio.enabled
        for control in self.controls:
            if isinstance(control, ttk.Widget):
                enabled(control, ready)
        enabled(self.open_button, self.job is None)
        enabled(self.link_button, self.job is None)
        enabled(self.join_button, self.job is None)
        self.resume_button.pack_forget()
        if self.job is None and any(item[0] != self.draft for item in self.drafts.list()):
            self.resume_button.pack(side="right", padx=(0, self.studio.px(8)), after=self.link_button)
        self.figure_box.pack_forget()
        if state is not None and 0 <= self.figure < len(state.stickers):
            self.figure_box.pack(fill="x", before=self.brand_row)
            kind = state.stickers[self.figure].kind
            self.figure_color.pack_forget()
            if kind not in ("emoji", "imagem", "esconder"):
                self.figure_color.pack(fill="x", pady=(self.studio.px(4), 0), before=self.figure_drop)
        enabled(self.undo_button, ready and bool(self.past))
        enabled(self.redo_button, ready and bool(self.future))
        enabled(self.compare_button, ready)
        enabled(self.reset_button, ready and bool(self.past))
        self.post_box.configure(state="readonly" if ready else "disabled")
        self.font_box.configure(state="readonly" if ready else "disabled")
        self.writing.configure(state="normal" if ready else "disabled")
        if ready:
            enabled(self.strength, self.state.edits.filter != "Original")
        enabled(self.teach_button, self.job is None)
        for button in self.mine_buttons:
            enabled(button, self.job is None if button is self.mine_buttons[-1] else ready)
        enabled(self.mine_buttons[1], ready and self.last_edits is not None)
        enabled(self.many_button, self.job is None)
        self.auto_button.configure(text="Editar de novo com IA" if state is not None and state.plan else "Editar com IA")
        plan = state.plan if state is not None else None
        self.auto_text.set("Não sabe editar? Clique acima. Depois é só escolher o estilo e a força." if plan is None else
                           "O que a IA fez: " + ", ".join(plan.notes) + "." + "".join(" " + tip for tip in plan.tips))
        self.plan_box.pack_forget()
        if plan is not None:
            self.plan_box.pack(fill="x", pady=(self.studio.px(10), 0), before=self.quality_box)
        spots = self.retouch.get() == "mancha"
        (self.light_box if spots else self.spot_box).pack_forget()
        (self.spot_box if spots else self.light_box).pack(fill="x")
        self.light_controls.pack_forget()
        if state is not None and 0 <= self.picked < len(state.edits.lights):
            self.light_controls.pack(fill="x")
        self.forget_button.pack_forget()
        if state is not None and state.edits.filter not in engine.BUILT_IN:
            self.forget_button.pack(fill="x", pady=(self.studio.px(6), 0))
            enabled(self.forget_button, ready)
        self.sync_background()
        for button in (self.save_button, self.send_button, self.use_button, self.folder_button, self.cancel_button):
            button.pack_forget()
        if self.helper is not None:
            self.cancel_button.pack(side="right")
        elif self.saved is not None and self.job is None:
            self.use_button.configure(text="Pôr no lugar da antiga" if self.back is not None else "Usar no meu Reel")
            self.use_button.pack(side="right")
            self.folder_button.pack(side="right", padx=(0, self.studio.px(8)))
            self.send_button.pack(side="right", padx=(0, self.studio.px(8)))
        else:
            self.save_button.pack(side="right")
            self.send_button.pack(side="right", padx=(0, self.studio.px(8)))
            enabled(self.save_button, ready)
        enabled(self.send_button, ready)
        kind = state.background.kind if state is not None and state.cut is not None else ""
        for name, box in (("desfocar", self.blur_box), ("cor", self.color_box), ("foto", self.picture_box)):
            box.pack(fill="x") if kind == name else box.pack_forget()
        self.check_box.pack_forget()
        if kind:
            self.check_box.pack(fill="x")
            amount = self.doubt_count(state)
            self.check_text.set(("Olhei duas vezes e não achei nada cortado errado. Se vir algo, pinte com o pincel."
                                 if state.doubts is not None else "Pinte ou clique para acertar o recorte.")
                                if not amount else "Marquei de vermelho 1 parte em que fiquei em dúvida." if amount == 1
                                else f"Marquei de vermelho {amount} partes em que fiquei em dúvida.")
        self.size_text.set(f"Tamanho agora: {state.base.width} × {state.base.height}" if state is not None else "")
        self.mark_filter()

    def sync_background(self) -> None:
        self.cut_tip.set("A IA separa a pessoa, o bicho ou o objeto sozinha." if self.cut_way.get() == "ia" else
                         "Você apaga o fundo com a varinha e o pincel.")
        self.again_button.pack_forget()
        if self.state is not None and self.state.cut is not None and self.state.background.kind:
            self.again_button.pack(fill="x", pady=(self.studio.px(6), 0), before=self.background_place)

    def shortcut(self, event, action) -> str | None:
        widget = event.widget
        if (not self.window.winfo_ismapped() or not isinstance(widget, tk.Misc)
                or widget.winfo_toplevel() is not self.window.winfo_toplevel()
                or widget.winfo_class() in {"Entry", "TEntry", "Text"}):
            return None
        action()
        return "break"

    # -- combinado com a tela principal ------------------------------------------------------------
    def shown(self) -> None:
        self.request()

    def hidden(self) -> None:
        self.stroke = self.drag = None

    def may_close(self) -> bool:
        if self.job == "save":
            self.studio.show_page("photo")
            messagebox.showinfo("Editar foto", "Espere a foto terminar de salvar.", parent=self.window)
            return False
        return not self.keep_changes()

    def release(self) -> None:
        if self.draft_due is not None:
            self.keep_now(wait=True)
        self.cancel()
