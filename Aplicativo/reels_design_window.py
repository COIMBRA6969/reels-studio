"""Janela dos modelos: a foto da pessoa já aparece dentro de cada um. Ela escolhe, troca textos e cores e usa."""
from __future__ import annotations

from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Event, Thread
import tkinter as tk
from tkinter import colorchooser, filedialog, messagebox, ttk
import traceback
from copy import deepcopy
from math import atan2, degrees, hypot

from PIL import Image, ImageDraw, ImageStat, ImageTk

import reels_brand
import reels_designs as engine
import reels_fonts
import reels_sheet
import reels_theme as theme

SHAPE_NAMES = {"4:5": "Feed", "1:1": "Quadrado", "9:16": "Story"}
FORM_NAMES = {"redonda": "Redonda", "reta": "Reta", "circulo": "Círculo", "fundo": "Fundo"}
GRIDS = {"0": "Sem grade", "24": "Pequena", "12": "Média", "6": "Grande"}  # em quantas partes a largura é dividida
PREVIEW = 1100  # lado maior das fotos usadas na prévia


def small_of(photo: Image.Image) -> Image.Image:
    made = photo.copy()
    made.thumbnail((PREVIEW, PREVIEW), Image.Resampling.LANCZOS, reducing_gap=3)
    return made


def bust() -> Image.Image:
    """Desenho de uma pessoa, para a miniatura mostrar a ideia antes do recorte ser feito."""
    image = Image.new("RGBA", (600, 700), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.ellipse((60, 380, 540, 1000), fill="#5c7cfa")
    draw.rounded_rectangle((250, 320, 350, 460), 40, fill="#e8b796")
    draw.ellipse((170, 40, 430, 330), fill="#4a3228")
    draw.ellipse((195, 90, 405, 365), fill="#f4c9a8")
    return image


class DesignWindow:
    """``cut(foto, progresso) -> RGBA ou None``; ``fetch(aviso) -> arquivo do link copiado``; ``done(fazer, arquivos, memória)``."""

    def __init__(self, parent, root, photo, cut, *, files, read, types, make_cut, fetch, done, memory: dict | None = None):
        self.root, self.read, self.types, self.make_cut, self.fetch, self.done = Path(root), read, types, make_cut, fetch, done
        memory = memory or {}
        self.photos, self.cuts, self.files = memory.get("photos") or [photo], memory.get("cuts") or [cut], memory.get("files") or list(files)
        self.small = [small_of(item) for item in self.photos]
        self.small_cuts = [item and small_of(item) for item in self.cuts]
        self.texts: dict[str, list[str]] = dict(memory.get("texts", {}))  # o que a pessoa escreveu em cada modelo
        self.colors: dict[str, tuple] = dict(memory.get("colors", {}))
        self.tweaks: dict[str, dict] = deepcopy(memory.get("tweaks", {}))  # lugar, tamanho, giro, cor e letra de cada peça
        self.chosen: str | None = None  # peça escolhida: "t0" (texto 0) ou "f1" (foto 1, só no modelo do zero)
        self.words: dict[int, list] = {}
        self.past: list = []
        self.past_key = None
        self.slots: dict[str, dict] = {name: dict(value) for name, value in memory.get("slots", {}).items()}
        self.now = memory.get("name", "Título atrás de você" if cut is not None else "Polaroid com fita")
        self.closed, self.busy, self.drag, self.pending = False, False, None, None
        self.events: SimpleQueue = SimpleQueue()
        self.wanted, self.wake = None, Event()
        self.thumbs: dict[str, ImageTk.PhotoImage] = {}
        self.order: list[str] = []
        self.own_colors = engine.palettes_of(self.small[0])
        self.brand = reels_brand.load(self.root)
        px = self.px = lambda value: theme.px(parent, value)
        top = self.top = reels_sheet.Sheet(parent)
        top.withdraw()
        theme.window(top, "Modelos")
        top.configure(bg=theme.BG)

        foot = tk.Frame(top, bg=theme.BG)
        foot.pack(side="bottom", fill="x", padx=px(16), pady=(px(8), px(14)))
        self.use = ttk.Button(foot, text="Usar este modelo", command=self.finish, style="Bg.Primary.TButton")
        self.use.pack(side="right")
        self.keep_button = ttk.Button(foot, text="Guardar modelo", command=self.keep, style="Bg.TButton")
        self.keep_button.pack(side="right", padx=(0, px(8)))
        theme.tooltip(self.keep_button, "Guarda do jeito que você deixou, em Meus, para usar de novo com outras fotos.")
        ttk.Button(foot, text="Cancelar", command=self.close, style="Bg.Ghost.TButton").pack(side="right", padx=(0, px(8)))
        self.told = tk.StringVar(master=top)
        self.told_label = tk.Label(foot, textvariable=self.told, bg=theme.BG, fg=theme.MUTED, font=theme.BODY, anchor="w", justify="left", wraplength=px(480))
        self.told_label.pack(side="left", fill="x", expand=True)

        # galeria
        room = parent.winfo_toplevel().winfo_width()
        self.across = 2 if room < 10 or room >= px(1080) else 1  # janela estreita: uma fila só, e sobra lugar para a arte e os botões
        left = tk.Frame(top, bg=theme.BG, width=px(304 if self.across == 2 else 196))
        left.pack(side="left", fill="y", padx=(px(16), px(6)), pady=(px(14), 0))
        left.pack_propagate(False)
        self.new = ttk.Button(left, text="＋  Começar do zero" if self.across == 2 else "Começar do zero", command=lambda: self.busy or self.choose(engine.BLANK.name), style="Bg.Primary.TButton")
        self.new.pack(fill="x", pady=(0, px(10)))
        copy = tk.Frame(left, bg=theme.BG)
        copy.pack(fill="x", pady=(0, px(8)))
        tk.Label(copy, text="Viu um modelo que gostou?", bg=theme.BG, fg=theme.TEXT, font=theme.BOLD, anchor="w").pack(fill="x", pady=(0, px(4)))
        row = tk.Frame(copy, bg=theme.BG)
        row.pack(fill="x")
        self.copy_buttons = [ttk.Button(row, text="Copiar do link", command=self.copy_link, style="Bg.TButton"),
                             ttk.Button(row, text="Copiar de uma foto", command=self.copy_file, style="Bg.TButton")]
        for button in self.copy_buttons:
            button.pack(side="left" if self.across == 2 else "top", fill="x", expand=True, padx=1, pady=1)
        theme.tooltip(self.copy_buttons[0], "Copie o link no CapCut, Pinterest ou Instagram e clique aqui. O app faz um modelo parecido com a sua foto.")
        theme.tooltip(self.copy_buttons[1], "Escolha um print ou uma imagem. O app faz um modelo parecido com a sua foto.")
        self.kind = tk.StringVar(master=top, value="Todos")
        self.kinds = tk.Frame(left, bg=theme.BG)
        self.kinds.pack(fill="x", pady=(0, px(6)))
        body = tk.Frame(left, bg=theme.BG)
        body.pack(fill="both", expand=True)
        self.list = tk.Canvas(body, bg=theme.BG, highlightthickness=0, cursor="hand2", yscrollincrement=1, width=px(140 * self.across))
        bar = ttk.Scrollbar(body, orient="vertical", command=self.list.yview)
        self.list.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.list.pack(side="left", fill="both", expand=True)
        self.list.bind("<Button-1>", self.pick)
        self.list.bind("<Button-3>", self.menu)
        self.list.bind("<MouseWheel>", lambda event: self.list.yview_scroll(-event.delta, "units"))

        # controles
        self.side = tk.Frame(top, bg=theme.BG, width=px(312 if self.across == 2 else 262))
        self.side.pack(side="right", fill="y", padx=(px(6), px(16)), pady=(px(14), 0))
        self.side.pack_propagate(False)
        self.shape = tk.StringVar(master=top, value=memory.get("shape", "4:5"))
        self.heading(self.side, "Formato", 0)
        self.segment(self.side, SHAPE_NAMES, self.shape, self.reshape)
        row = tk.Frame(self.side, bg=theme.BG)
        row.pack(fill="x", pady=(px(8), px(2)))
        tk.Label(row, text="Cores", bg=theme.BG, fg=theme.TEXT, font=theme.BOLD, anchor="w").pack(side="left")
        brand = ttk.Button(row, text="Minha marca", command=self.use_brand, style="Bg.Ghost.TButton", takefocus=False)
        brand.pack(side="right")
        theme.tooltip(brand, "Põe as suas cores, a sua letra no título e o seu @. O logo vai depois: use o modelo e, em Figurinhas, clique em Minha marca.")
        self.swatches = tk.Canvas(self.side, bg=theme.BG, highlightthickness=0, height=px(40), cursor="hand2")
        self.swatches.pack(fill="x")
        self.swatches.bind("<Button-1>", self.pick_colors)
        self.base = tk.StringVar(master=top, value="desenho")  # modelo copiado: desenho original ou só a foto da pessoa
        self.base_row = tk.Frame(self.side, bg=theme.BG)
        self.heading(self.base_row, "O que fica no fundo", 6)
        self.segment(self.base_row, {"desenho": "O desenho", "foto": "Minha foto"}, self.base, self.set_base, 2)
        self.fields = tk.Frame(self.side, bg=theme.BG)
        self.fields.pack(fill="x")
        self.photo_title = self.heading(self.side, "Fotos")
        self.photo_row = tk.Frame(self.side, bg=theme.BG)
        self.photo_row.pack(fill="x")
        self.form = tk.StringVar(master=top)
        self.form_row = tk.Frame(self.side, bg=theme.BG)
        self.heading(self.form_row, "Formato da foto escolhida")
        self.segment(self.form_row, FORM_NAMES, self.form, self.set_form, 2)

        middle = tk.Frame(top, bg=theme.BG)
        middle.pack(side="left", fill="both", expand=True, padx=px(6), pady=(px(14), 0))
        tools = tk.Frame(middle, bg=theme.BG)
        tools.pack(side="bottom", fill="x", pady=(px(8), 0))
        self.tools = {}
        for index, (key, text, action, tip) in enumerate((
                ("mais", "+ Texto", self.add_text, "Põe mais um texto na arte."),
                ("letra", "Letra", self.pick_font, "Troca a letra do texto escolhido."),
                ("cor", "Cor", self.pick_ink, "Troca a cor do texto escolhido."),
                ("menor", "Menor", lambda: self.grow(1 / 1.08), "Diminui a peça escolhida."),
                ("maior", "Maior", lambda: self.grow(1.08), "Aumenta a peça escolhida."),
                ("girar", "Girar", lambda: self.spin(5), "Gira um pouco. Para girar à vontade, puxe a bolinha de cima da peça."),
                ("frente", "Na frente", self.front, "Põe o texto na frente da pessoa e das fotos, ou volta para trás."),
                ("volta", "Original", self.plain, "Volta a peça escolhida ao lugar, tamanho, cor e letra de antes."),
                ("apagar", "Apagar", self.erase, "Tira a peça escolhida da arte."),
                ("desfazer", "Desfazer", self.undo, "Volta a última mudança (Ctrl+Z)."))):
            tools.grid_columnconfigure(index % 5, weight=1, uniform="partes")
            button = self.tools[key] = ttk.Button(tools, text=text, command=action, style="Bg.TButton" if self.across == 2 else "Bg.Tight.TButton", takefocus=False)
            button.grid(row=index // 5, column=index % 5, sticky="ew", padx=1, pady=1)
            theme.tooltip(button, tip)
        self.grid, self.snap = tk.StringVar(master=top, value="0"), tk.BooleanVar(master=top, value=True)
        lines = tk.Frame(middle, bg=theme.BG)
        lines.pack(side="bottom", fill="x", pady=(px(6), 0))
        align = ttk.Checkbutton(lines, text="Alinhar", variable=self.snap, style="Bg.TCheckbutton", takefocus=False)
        align.pack(side="right", padx=(px(8), 0))
        theme.tooltip(align, "Ao arrastar, a peça gruda no meio, na grade e no alinhamento das outras peças.")
        self.segment(lines, GRIDS, self.grid, self.request, 4)
        self.parts: list = []
        self.view = tk.Canvas(middle, bg="black", highlightthickness=0, width=px(470), height=px(520), cursor="fleur")
        self.view.pack(fill="both", expand=True)
        for event, action in (("<Configure>", lambda _event: self.request()), ("<Button-1>", self.press), ("<B1-Motion>", self.move),
                              ("<ButtonRelease-1>", self.release), ("<MouseWheel>", self.wheel),
                              ("<Button-3>", lambda event: self.press(event, True)), ("<B3-Motion>", self.move), ("<ButtonRelease-3>", self.release),
                              ("<Left>", lambda _event: self.nudge(-1, 0)), ("<Right>", lambda _event: self.nudge(1, 0)), ("<Up>", lambda _event: self.nudge(0, -1)),
                              ("<Down>", lambda _event: self.nudge(0, 1)), ("<Delete>", lambda _event: self.erase()), ("<Motion>", self.hover)):
            self.view.bind(event, action)
        top.bind("<Escape>", lambda _event: self.select(None) if self.chosen else self.close())
        top.bind("<Control-z>", self.undo)
        top.protocol("WM_DELETE_WINDOW", self.close)
        top.take = self.take
        self.mini = px(134) - 2  # medido aqui: a outra linha de trabalho não pode falar com a janela
        self.shown = (0, 0, 1, 1)
        self.spots: list = []
        Thread(target=self.painter, daemon=True).start()
        self.show_kinds()
        theme.fit(top, parent=parent)
        top.deiconify()
        self.choose(self.now)
        self.poll()

    # -- peças
    def heading(self, parent, text: str, above: int = 10):
        label = tk.Label(parent, text=text, bg=theme.BG, fg=theme.TEXT, font=theme.BOLD, anchor="w")
        label.pack(fill="x", pady=(self.px(above), self.px(4)))
        return label

    def segment(self, parent, options: dict, variable, action, wide: int = 3) -> None:
        box = tk.Frame(parent, bg=theme.BG)
        box.pack(fill="x")
        for index, (value, name) in enumerate(options.items()):
            box.grid_columnconfigure(index % wide, weight=1, uniform="partes")
            ttk.Radiobutton(box, text=name, value=value, variable=variable, command=action, style="Bg.Segment.TRadiobutton" if self.across == 2 else "Bg.Tight.TRadiobutton").grid(
                row=index // wide, column=index % wide, sticky="ew", padx=1, pady=1)

    def tell(self, text: str, wrong: bool = False) -> None:
        self.told.set(text)
        self.told_label.configure(fg=theme.TEXT if wrong else theme.MUTED)

    # -- modelos
    def every(self) -> dict[str, engine.Design]:
        import reels_design_copy
        found = {}
        for name in reversed(reels_design_copy.names(self.root)):
            try:
                found[name] = reels_design_copy.design(self.root, name)
            except (OSError, ValueError, KeyError, TypeError):
                continue
        return {engine.BLANK.name: engine.BLANK, **found, **{item.name: item for item in engine.DESIGNS}}

    def show_kinds(self) -> None:
        self.designs = self.every()
        for child in self.kinds.winfo_children():
            child.destroy()
        kinds = list(dict.fromkeys(["Todos", *(item.kind for item in self.designs.values())]))
        if self.kind.get() not in kinds:
            self.kind.set("Todos")
        self.segment(self.kinds, {name: name for name in kinds}, self.kind, self.arrange, 3 if len(kinds) > 4 and self.across == 2 else 2)
        self.arrange()

    def arrange(self) -> None:
        kind = self.kind.get()
        self.order = [name for name, item in self.designs.items() if kind in ("Todos", item.kind)]
        self.list.yview_moveto(0)
        self.draw_list()
        self.wake.set()

    def cell(self, index: int) -> tuple[int, int]:
        return index % self.across * self.px(140), index // self.across * self.px(206)

    def draw_list(self) -> None:
        px, view = self.px, self.list
        view.delete("all")
        for index, name in enumerate(self.order):
            left, top = self.cell(index)
            image = self.thumbs.get(name)
            view.create_rectangle(left + 2, top + 2, left + px(134), top + px(134 * 1.25), fill=theme.CARD, outline="")
            if image is not None:
                view.create_image(left + 2, top + 2, anchor="nw", image=image)
            if name == self.now:
                view.create_rectangle(left + 2, top + 2, left + px(134), top + px(134 * 1.25), outline=theme.ACCENT_MARK, width=px(3))
            view.create_text(left + px(68), top + px(180), text=name, fill=theme.TEXT, font=(theme.FONT, 8), width=px(130), justify="center")
        view.configure(scrollregion=(0, 0, px(140 * self.across), max(1, -(-len(self.order) // self.across)) * px(206)))

    def pick(self, event) -> None:
        px, x, y = self.px, event.x, self.list.canvasy(event.y)
        index = int(y // px(206)) * self.across + min(int(x // px(140)), self.across - 1)
        if 0 <= index < len(self.order) and not self.busy:
            self.choose(self.order[index])

    def menu(self, event) -> None:
        self.pick(event)
        import reels_design_copy
        if self.now in reels_design_copy.names(self.root) and not self.busy and messagebox.askyesno("Apagar modelo", f"Apagar o modelo “{self.now}”?", parent=self.top):
            reels_design_copy.drop(self.root, self.now)
            for kept in (self.texts, self.tweaks, self.slots, self.colors, self.thumbs):
                kept.pop(self.now, None)
            self.now = "Polaroid com fita"
            self.show_kinds()
            self.choose(self.now)

    @property
    def design(self) -> engine.Design:
        return self.designs[self.now]

    def choose(self, name: str) -> None:
        self.now = name if name in self.designs else next(iter(self.designs))
        self.chosen, self.past, self.past_key, self.words = None, [], None, {}
        self.tweaks.setdefault(self.now, deepcopy(self.design.tweaks))
        import reels_design_copy
        if self.now in reels_design_copy.names(self.root):
            self.shape.set(reels_design_copy.shape(self.root, self.now))
        self.draw_list()
        self.show_fields()
        self.show_photos()
        self.form_row.pack_forget()
        self.show_base()
        self.show_tools()
        self.draw_colors()
        self.hint()
        self.request()
        if self.design.cut and self.cuts[0] is None and not self.busy:
            self.separate()

    def hint(self) -> None:
        missing = self.need - len(self.photos)
        self.tell(f"Este modelo usa {self.need} fotos. Escolha mais {missing} em Fotos." if missing > 0 else
                  "Clique numa palavra para escrever. Arraste qualquer peça; puxe a bolinha para aumentar ou girar. Botão direito mexe na foto dentro da moldura.")

    def show_fields(self) -> None:
        for child in self.fields.winfo_children():
            child.destroy()
        self.fields.configure(height=1)  # vazio, o quadro não encolhe sozinho
        px, design = self.px, self.design
        written = self.texts.setdefault(self.now, [sample for _name, sample in design.fields])
        self.boxes = []
        fixed = len(design.fields) if design.drawn < 0 else design.drawn
        picked = int(self.chosen[1:]) if self.chosen and self.chosen[0] == "t" else -1
        for index in range(len(written)):  # os textos do modelo, sempre; dos que a pessoa pôs, só o escolhido
            if index >= fixed and index != picked:
                self.boxes.append(None)
                continue
            name = design.fields[index][0] if index < fixed else "Texto escolhido"
            tk.Label(self.fields, text=name, bg=theme.BG, fg=theme.MUTED, font=theme.BODY, anchor="w").pack(fill="x", pady=(px(8 if index == 0 else 4), px(2)))
            long = "\n" in written[index] or len(written[index]) > 26
            box = tk.Text(self.fields, height=2 if long else 1, wrap="word", bg=theme.INPUT, fg=theme.TEXT, insertbackground=theme.TEXT, relief="flat",
                          font=theme.BODY, padx=px(8), pady=px(5), highlightthickness=1, highlightbackground=theme.INPUT, highlightcolor=theme.ACCENT_MARK, undo=True)
            box.insert("1.0", written[index])
            box.pack(fill="x")
            box.bind("<Button-1>", lambda _event, index=index: self.select(f"t{index}"), add="+")
            box.bind("<KeyRelease>", lambda _event, index=index, box=box: self.typed(index, box))
            box.bind("<Tab>", lambda event: (event.widget.tk_focusNext().focus_set(), "break")[1])
            box.bind("<FocusIn>", lambda event, index=index: event.widget.tag_add("sel", "1.0", "end-1c") if self.sample(index) else None)
            self.boxes.append(box)

    def typed(self, index: int, box) -> None:
        text = box.get("1.0", "end-1c")
        if index < len(self.texts[self.now]) and text != self.texts[self.now][index]:
            self.remember(f"texto {index}")
            self.texts[self.now][index] = text
            box.configure(height=2 if "\n" in text or len(text) > 26 else 1)
            self.request()

    def sample(self, index: int) -> bool:
        """Ainda é o texto de exemplo: escrever troca tudo."""
        text = self.texts[self.now][index]
        return text == "Escreva aqui" or index < len(self.design.fields) and text == self.design.fields[index][1]

    # -- mexer nas peças
    def tweak(self, key: str | None = None) -> dict:
        return self.tweaks.setdefault(self.now, {}).setdefault(key or self.chosen, {})

    def remember(self, step=None) -> None:
        """Guarda como estava, para Desfazer. Passos seguidos com o mesmo nome (digitar, rodinha) contam como um só."""
        if step is None or step != self.past_key:
            self.past.append(deepcopy((self.texts[self.now], self.tweaks.get(self.now, {}), self.slots.get(self.now, {}), self.colors.get(self.now))))
            del self.past[:-40]
        self.past_key = step
        self.show_tools()

    def undo(self, _event=None) -> str:
        if self.past:
            self.texts[self.now], self.tweaks[self.now], self.slots[self.now], colors = self.past.pop()
            self.colors.pop(self.now, None) if colors is None else self.colors.update({self.now: colors})
            self.past_key = None
            self.select(None)
            self.show_base()
            self.show_photos()
            self.draw_colors()
            self.request()
        return "break"

    def select(self, key: str | None, write: bool = False) -> None:
        changed, self.chosen = key != self.chosen, key
        if changed:
            keep = self.top.focus_get()
            own = [index for index in range(len(self.texts[self.now])) if index >= (len(self.design.fields) if self.design.drawn < 0 else self.design.drawn)]
            if own or key is None:
                self.show_fields()
            elif keep is None:
                self.view.focus_set()
        if self.design.free and key and key[0] == "f":
            self.form.set(self.tweak().get("form", "redonda"))
            self.form_row.pack(fill="x")
        else:
            self.form_row.pack_forget()
        self.show_tools()
        self.marks()
        if write and key and key[0] == "t" and (box := self.boxes[int(key[1:])]) is not None:
            box.focus_set()
            box.mark_set("insert", "end-1c")

    def show_tools(self) -> None:
        text, piece = bool(self.chosen and self.chosen[0] == "t"), bool(self.chosen)
        for key, ready in (("letra", text), ("cor", text or piece and self.chosen[0] == "e"), ("menor", piece), ("maior", piece), ("girar", piece), ("frente", text or piece and not self.design.free), ("volta", piece), ("apagar", piece), ("desfazer", bool(self.past))):
            self.tools[key].state(["!disabled" if ready else "disabled"])

    def place(self, key: str | None = None):
        """Onde a peça está na prévia (esquerda, topo, direita, baixo)."""
        key = key or self.chosen
        if key and key[0] in "ef":
            return next((box for name, box in self.parts if name == key), None)
        boxes = self.words.get(int(key[1:])) if key else None
        return boxes and (min(box[0] for box in boxes), min(box[1] for box in boxes), max(box[2] for box in boxes), max(box[3] for box in boxes))

    def marks(self) -> None:
        """Moldura da peça escolhida, com a bolinha de tamanho (embaixo) e a de girar (em cima)."""
        view, px = self.view, self.px
        view.delete("marca")
        self.knobs = {}
        box = self.place()
        if not box:
            return
        left, top, right, down = box[0] + self.shown[0] - 4, box[1] + self.shown[1] - 4, box[2] + self.shown[0] + 4, box[3] + self.shown[1] + 4
        view.create_rectangle(left, top, right, down, outline="#000000", width=3, tags="marca")
        view.create_rectangle(left, top, right, down, outline="#ffffff", width=1, dash=(5, 3), tags="marca")
        inside = lambda x, y: (min(max(x, px(9)), view.winfo_width() - px(9)), min(max(y, px(9)), view.winfo_height() - px(9)))
        self.knobs = {"tamanho": inside(right, down), "girar": inside((left + right) / 2, top - px(16))}
        for name, (x, y) in self.knobs.items():
            view.create_oval(x - px(7), y - px(7), x + px(7), y + px(7), fill=theme.ACCENT_MARK if name == "tamanho" else "#ffffff", outline="#000000", tags="marca")

    def hover(self, event) -> None:
        near = next((name for name, (x, y) in getattr(self, "knobs", {}).items() if hypot(event.x - x, event.y - y) < self.px(11)), None)
        self.view.configure(cursor={"tamanho": "sizing", "girar": "exchange"}.get(near) or ("hand2" if self.word_at(event) is not None or self.part_at(event) else "fleur"))

    def word_at(self, event) -> int | None:
        x, y, room = event.x - self.shown[0], event.y - self.shown[1], self.px(4)
        found = [(max(0, box[2] - box[0]) * max(0, box[3] - box[1]), index) for index, boxes in self.words.items() for box in boxes
                 if box[0] - room <= x <= box[2] + room and box[1] - room <= y <= box[3] + room]
        return min(found)[1] if found else None  # um texto pequeno por cima de um grande ganha

    def part_at(self, event) -> str | None:
        """O que está debaixo do mouse (texto, enfeite, moldura ou botão); o menor ganha, para dar para pegar o que está em cima."""
        x, y, room = event.x - self.shown[0], event.y - self.shown[1], self.px(4)
        found = [((box[2] - box[0]) * (box[3] - box[1]), -order, name) for order, (name, box) in enumerate(self.parts)
                 if box[0] - room <= x <= box[2] + room and box[1] - room <= y <= box[3] + room]
        word = self.word_at(event)
        if word is not None:
            found += [((box[2] - box[0]) * (box[3] - box[1]), 1, f"t{word}") for box in self.words[word]
                      if box[0] - room <= x <= box[2] + room and box[1] - room <= y <= box[3] + room]
        return min(found)[2] if found else None

    def stick(self, box, change: tuple, own: str) -> tuple:
        """Quanto andar para a borda ou o meio da peça cair no meio, na grade ou alinhado com outra peça."""
        wide, tall, near, cells = self.shown[2], self.shown[3], self.px(5), int(self.grid.get())
        others = [other for name in {*(f"t{index}" for index in self.words), *(name for name, _box in self.parts)} if name != own and (other := self.place(name))]
        made, self.guides = [], []
        for axis, (side, room) in enumerate((("x", wide), ("y", tall))):
            low, high = box[axis] + change[axis], box[axis + 2] + change[axis]
            lines = [room / 2, *(value for other in others for value in (other[axis], (other[axis] + other[axis + 2]) / 2, other[axis + 2]))]
            if cells:
                step = wide / cells
                lines += [room / 2 + number * step for number in range(-int(room / 2 / step), int(room / 2 / step) + 1)]
            best = min(((abs(line - mine), line - mine, line) for line in lines if 0 <= line <= room for mine in ((low + high) / 2, low, high)), default=(near, 0, 0))
            stuck = self.snap.get() and best[0] < near
            made.append(change[axis] + (best[1] if stuck else 0))
            if stuck:
                self.guides.append((side, round(best[2])))
        return tuple(made)

    def nudge(self, across: int, down: int) -> str:
        if self.chosen:
            self.remember("setas")
            tweak = self.tweak()
            tweak["x"], tweak["y"] = tweak.get("x", 0) + across * .005, tweak.get("y", 0) + down * .005
            self.request()
        return "break"

    def grow(self, by: float) -> None:
        if self.chosen:
            self.remember("tamanho")
            tweak = self.tweak()
            tweak["size"] = min(max(tweak.get("size", 1) * by, .2), 5)
            self.request()

    def spin(self, by: float) -> None:
        if self.chosen:
            self.remember("girar")
            tweak = self.tweak()
            tweak["turn"] = (tweak.get("turn", 0) - by + 180) % 360 - 180
            self.request()

    def front(self) -> None:
        if self.chosen and (self.chosen[0] == "t" or not self.design.free):
            self.remember()
            self.tweak()["front"] = not self.tweak().get("front")
            self.request()

    def plain(self) -> None:
        if self.chosen:
            self.remember()
            self.tweaks[self.now][self.chosen] = deepcopy(self.design.tweaks.get(self.chosen, {}))
            self.request()

    @property
    def need(self) -> int:
        """Quantas fotos o modelo usa agora: com "Minha foto" no fundo, um copiado usa só uma."""
        on = self.tweaks.get(self.now, {}).get("arte", {}).get("on", self.design.art)
        return 1 if self.design.art is not None and not on else self.design.photos

    def show_base(self) -> None:
        self.base_row.pack_forget()
        if self.design.art is not None:
            self.base.set("desenho" if self.tweaks.get(self.now, {}).get("arte", {}).get("on", self.design.art) else "foto")
            self.base_row.pack(fill="x", before=self.fields)

    def set_base(self) -> None:
        self.remember()
        self.tweaks.setdefault(self.now, {})["arte"] = {"on": self.base.get() == "desenho"}
        self.select(None)
        self.show_photos()
        self.hint()
        self.request()

    def set_form(self) -> None:
        if self.chosen and self.chosen[0] == "f":
            self.remember()
            self.tweak()["form"] = self.form.get()
            self.request()

    def add_text(self) -> None:
        self.remember()
        texts = self.texts[self.now]
        texts.append("Escreva aqui")
        self.tweaks.setdefault(self.now, {})[f"t{len(texts) - 1}"] = {"y": (len(texts) % 4) * .08 - .12}
        self.request()
        self.select(f"t{len(texts) - 1}", True)
        self.tell("Escreva ao lado e arraste o texto para onde quiser.")

    def erase(self) -> str:
        if self.chosen:
            self.remember()
            index, tweaks = int(self.chosen[1:]), self.tweaks.setdefault(self.now, {})
            if self.chosen[0] in "ef":
                self.tweak()["off"] = True
            elif index < (len(self.design.fields) if self.design.drawn < 0 else self.design.drawn):
                self.texts[self.now][index] = ""  # o campo continua ao lado, para escrever de novo
            else:
                del self.texts[self.now][index]
                tweaks.pop(f"t{index}", None)
                for later in range(index + 1, len(self.texts[self.now]) + 1):
                    if f"t{later}" in tweaks:
                        tweaks[f"t{later - 1}"] = tweaks.pop(f"t{later}")
            self.words = {}
            self.select(None)
            self.show_fields()
            self.request()
        return "break"

    def keep(self) -> None:
        """Guarda o que está na tela em Meus."""
        import reels_design_copy
        if self.busy:
            return
        mine = reels_design_copy.is_own(self.root, self.now)
        if mine and (answer := messagebox.askyesnocancel("Guardar modelo", f"Trocar o modelo “{self.now}” por este?\n\nSim: troca.\nNão: guarda como um novo.", parent=self.top)) is None:
            return
        old, now = mine and answer, self.now
        name = now if old else reels_sheet.ask("Guardar modelo", "Nome do modelo:", parent=self.top)
        if not name:
            return
        try:
            made = reels_design_copy.keep_own(self.root, name, now, self.shape.get(), self.texts[now], self.colors.get(now, self.design.colors[0]),
                                              self.tweaks.get(now, {}), replace=bool(old))
        except (OSError, ValueError) as error:
            self.tell(str(error) if isinstance(error, ValueError) else "Não consegui guardar. Veja se há espaço no disco.", True)
            return
        self.slots[made] = dict(self.slots.get(now, {}))
        for kept in (self.texts, self.tweaks, self.colors, self.thumbs):
            kept.pop(made, None)
        if not old:  # o de origem volta a ser como era
            for kept in (self.texts, self.tweaks, self.colors, self.slots):
                kept.pop(now, None)
        self.kind.set("Meus")
        self.show_kinds()
        self.fresh()
        self.choose(made)
        self.tell(f"“{made}” guardado em Meus. As fotos não são guardadas junto.", True)

    # -- cores e letra
    def palettes(self) -> list[tuple]:
        first = [reels_brand.palette(self.brand)] if self.brand else []  # a da marca vem antes; cabem seis
        return list(dict.fromkeys(tuple(item) for item in (*first, *self.design.colors[:4 - len(first)], *self.own_colors)))

    def draw_colors(self) -> None:
        view, px = self.swatches, self.px
        view.delete("all")
        chosen = self.colors.get(self.now, self.design.colors[0])
        self.color_spots = []
        for index, colors in enumerate(self.palettes()):
            left = px(36) + index * px(43 if self.across == 2 else 37) + 2
            for part, color in enumerate(colors):
                view.create_rectangle(left + part * px(12), px(4), left + (part + 1) * px(12), px(34), fill=color, outline="")
            view.create_rectangle(left - 1, px(3), left + px(36), px(35), outline=theme.ACCENT_MARK if tuple(colors) == tuple(chosen) else theme.MUTED,
                                  width=px(3) if tuple(colors) == tuple(chosen) else 1)
            self.color_spots.append((left, left + px(38), tuple(colors)))
        left = 2  # outra cor de fundo
        view.create_rectangle(left - 1, px(3), left + px(26), px(35), outline=theme.MUTED)
        view.create_text(left + px(13), px(19), text="+", fill=theme.TEXT, font=theme.TITLE)
        self.other_color = left, left + px(28)

    def pick_colors(self, event) -> None:
        for left, right, colors in self.color_spots:
            if left <= event.x <= right:
                self.set_colors(colors)
                return
        if self.other_color[0] <= event.x <= self.other_color[1]:
            now = self.colors.get(self.now, self.design.colors[0])
            picked = colorchooser.askcolor(now[0], parent=self.top, title="Cor do fundo")[1]
            if picked:
                self.set_colors((picked, now[1], now[2]))

    def set_colors(self, colors: tuple) -> None:
        self.remember()
        self.colors[self.now] = colors
        self.draw_colors()
        self.request()

    def pick_ink(self) -> None:
        if self.chosen and self.chosen[0] in "te":
            now = self.tweak().get("color") or self.colors.get(self.now, self.design.colors[0])[1]
            picked = colorchooser.askcolor(now, parent=self.top, title="Escolha a cor")[1]
            if picked:
                self.remember()
                self.tweak()["color"] = picked
                self.request()

    def pick_font(self) -> None:
        from reels_font_window import FontWindow
        if self.chosen and self.chosen[0] == "t":
            self.font_window = FontWindow(self.top, self.root, self.tweak().get("font", ""), self.texts[self.now][int(self.chosen[1:])], self.set_font)

    def set_font(self, name: str) -> None:
        if self.chosen and self.chosen[0] == "t":
            self.remember("letra")
            self.tweak()["font"] = name
            self.request()

    # -- minha marca
    def use_brand(self) -> None:
        if self.busy:
            return
        self.brand = reels_brand.load(self.root)
        if self.brand is None:
            import reels_brand_window

            def done(brand) -> None:
                if self.closed:
                    return
                self.brand = brand
                self.draw_colors()
                if brand is not None:
                    self.put_brand()
            reels_brand_window.show(self, self.top, self.root, done, self.small[0])
        else:
            self.put_brand()

    def put_brand(self) -> None:
        """Cores, letra no título e o @ como mais um texto. Um Desfazer volta tudo."""
        brand, design, texts = self.brand, self.design, self.texts[self.now]
        self.remember()
        self.colors[self.now] = reels_brand.palette(brand)
        fixed = len(design.fields) if design.drawn < 0 else design.drawn
        if brand.font and fixed and texts:
            self.tweak("t0")["font"] = brand.font
        words = "\n".join(line for line in (brand.handle, brand.footer) if line)
        if words:
            index = next((index for index in range(fixed, len(texts)) if texts[index] == words), len(texts))
            if index == len(texts):
                texts.append(words)
            x, y, color = self.free_place(brand, index)
            self.tweaks[self.now][f"t{index}"] = {"x": x, "y": y, "size": .5, "front": True, **({"color": color} if color else {}),
                                                 **({"font": brand.font} if brand.font else {})}
        self.words = {}
        self.select(None)
        self.show_fields()
        self.draw_colors()
        self.request()
        self.tell("Marca aplicada." + (" O logo: use o modelo e, em Figurinhas, clique em Minha marca." if brand.logo else ""), True)

    def free_place(self, brand, own: int) -> tuple[float, float, str | None]:
        """Onde pôr o @ (desvio do meio) e a cor: perto do canto da marca, onde não há texto nem enfeite por baixo."""
        story = self.shape.get() == "9:16"  # no Story os botões da rede cobrem as pontas
        high = .36 if story else .43
        x = -.24 if "esquerda" in brand.corner else .24 if "direita" in brand.corner else 0
        y = high if brand.corner.startswith("baixo") else -high
        wide = self.shown[2] if self.shown[2] > 60 else 360  # do tamanho da prévia, as linhas quebram igual
        tall = round(wide / engine.SHAPES[self.shape.get()])
        more = self.arguments()
        more["texts"] = [text for index, text in enumerate(more["texts"]) if index != own]
        more["tweaks"].pop(f"t{own}", None)
        board = engine.make(self.design, (wide, tall), self.small, self.small_cuts, **more)  # como fica, sem o @
        gray = board.image.convert("L")
        taken = [box for boxes in board.words.values() for box in boxes]
        taken += [box for _name, box in board.parts if (box[2] - box[0]) * (box[3] - box[1]) < wide * tall / 8]  # selos e enfeites pequenos

        def part(spot):
            left, top = (.5 + spot[0] - .2) * wide, (.5 + spot[1] - .072) * tall
            return left, top, left + .4 * wide, top + .144 * tall

        def cost(spot) -> float:
            left, top, right, down = part(spot)
            under = sum(max(0, min(right, box[2]) - max(left, box[0])) * max(0, min(down, box[3]) - max(top, box[1])) for box in taken)
            busy = ImageStat.Stat(gray.crop(tuple(round(value) for value in (left, top, right, down)))).stddev[0]
            far = abs(spot[0] - x) + abs(spot[1] - y)
            return under / ((right - left) * (down - top)) * 300 + busy * 1.5 + far * 20
        places = [(across, up) for across in (x, 0, -.24, .24) for up in (y, -y, y * .8, -y * .8, y * .62, -y * .62)]
        best = min(dict.fromkeys(places), key=cost)
        behind = ImageStat.Stat(gray.crop(tuple(round(value) for value in part(best)))).mean[0] / 255
        back, ink, _accent = reels_brand.palette(brand)
        color = None
        if abs(behind - engine.light(ink)) < .35:  # a letra sumiria: usa a cor do fundo ou preto/branco
            color = back if abs(behind - engine.light(back)) >= .35 else "#111111" if behind > .5 else "#ffffff"
        return best[0], best[1], color

    # -- fotos
    def show_photos(self) -> None:
        for child in self.photo_row.winfo_children():
            child.destroy()
        px, need = self.px, min(5, len(self.photos) + 1) if self.design.free else self.need
        self.minis = []
        for index in range(need):
            has = index < len(self.photos)
            image = Image.new("RGB", (px(56), px(56)), theme.CARD)
            if has:
                from PIL import ImageOps
                image = ImageOps.fit(self.small[index], (px(56), px(56)))
            self.minis.append(ImageTk.PhotoImage(image, master=self.top))
            button = tk.Label(self.photo_row, image=self.minis[-1], text="" if has else "+", compound="center", fg=theme.TEXT, font=theme.TITLE, bg=theme.CARD, cursor="hand2")
            button.pack(side="left", padx=(0, px(6)))
            button.bind("<Button-1>", lambda _event, index=index: self.pick_photo(index))
            theme.tooltip(button, "Trocar esta foto" if has else "Escolher fotos")

    def pick_photo(self, index: int) -> None:
        if self.busy:
            return
        if index < len(self.photos):
            name = filedialog.askopenfilename(parent=self.top, title="Escolha a foto", filetypes=self.types)
            names = [name] if name else []
        else:
            index = len(self.photos)
            names = list(filedialog.askopenfilenames(parent=self.top, title="Escolha as fotos", filetypes=self.types))[:(5 if self.design.free else self.need) - index]
        self.put_photos(index, names)

    def take(self, photos, _videos, _sounds) -> bool:
        """Fotos soltas na janela: ocupam os lugares vazios ou trocam a primeira."""
        if self.busy or not photos:
            return False
        room = (5 if self.design.free else self.need) - len(self.photos)
        self.put_photos(len(self.photos) if room > 0 else 0, photos[:max(1, room)])
        return True

    def put_photos(self, index: int, names) -> None:
        if names:
            self.work("fotos", "Abrindo a foto…", lambda report, progress: (index, [(Path(name), self.read(Path(name))) for name in names]))

    def separate(self) -> None:
        photo = self.photos[0]
        self.work("recorte", "Separando você do fundo… Leva cerca de 1 minuto. A prévia mostra um desenho no lugar.",
                  lambda report, progress: (photo, self.make_cut(photo, progress)))

    # -- copiar de um exemplo
    def copy_link(self) -> None:
        if not self.busy:
            self.fetch(lambda find: self.copy(lambda report: find(report)), lambda text: self.tell(text, True))

    def copy_file(self) -> None:
        if not self.busy:
            name = filedialog.askopenfilename(parent=self.top, title="Escolha a imagem do modelo", filetypes=self.types)
            if name:
                self.copy(lambda report: Path(name))

    def copy(self, find) -> None:
        def work(report, progress):
            import reels_design_copy
            image = self.read(find(report))
            return reels_design_copy.keep(self.root, reels_design_copy.study(self.root, image, report, progress))  # guarda também o desenho
        self.work("copia", "Abrindo o modelo de exemplo…", work)

    # -- trabalhos demorados
    def work(self, kind: str, message: str, action) -> None:
        self.busy = True
        self.tell(message, True)
        self.sync()
        events = self.events

        def run() -> None:
            try:
                events.put((kind, action(lambda text: events.put(("aviso", text)), lambda value: events.put(("parte", value)))))
            except Exception as error:
                events.put(("erro", (error, traceback.format_exc())))
        Thread(target=run, daemon=True).start()

    def sync(self) -> None:
        state = ["disabled" if self.busy else "!disabled"]
        for button in (self.use, self.keep_button, self.new, *self.copy_buttons):
            button.state(state)

    def poll(self) -> None:
        if self.closed:
            return
        try:
            while True:
                kind, value = self.events.get_nowait()
                if kind == "previa":
                    self.put(*value)
                elif kind == "mini":
                    name, image = value
                    self.thumbs[name] = ImageTk.PhotoImage(image, master=self.top)
                    self.draw_list()
                elif kind == "aviso":
                    self.last_message = value
                    self.tell(value, True)
                elif kind == "parte":
                    if self.busy:
                        self.use.configure(text=f"{round(value * 100)}%")
                else:
                    self.busy = False
                    self.use.configure(text="Usar este modelo")
                    self.sync()
                    self.arrived(kind, value)
        except Empty:
            pass
        self.top.after(40, self.poll)

    def arrived(self, kind: str, value) -> None:
        if kind == "erro":
            error, self.detail = value
            self.tell(str(error) if isinstance(error, (ValueError, RuntimeError)) else "Não consegui concluir. Tente de novo.", True)
        elif kind == "recorte":
            photo, cut = value
            if self.photos[0] is not photo:
                self.choose(self.now)
            elif cut is None:
                self.tell("Não achei uma pessoa separada do fundo nesta foto. Escolha outro modelo ou troque a foto.", True)
            else:
                self.cuts[0], self.small_cuts[0] = cut, small_of(cut)
                self.fresh()
                self.hint()
        elif kind == "fotos":
            index, found = value
            for number, (path, photo) in enumerate(found):
                for items, item in ((self.photos, photo), (self.small, small_of(photo)), (self.cuts, None), (self.small_cuts, None), (self.files, path)):
                    items[index + number:index + number + 1] = [item]
            if index == 0:
                self.own_colors = engine.palettes_of(self.small[0])
            for slots in self.slots.values():
                slots.pop(index, None)
            self.tweaks.get(engine.BLANK.name, {}).get(f"f{index}", {}).pop("off", None)
            if self.now in self.tweaks:
                self.tweaks[self.now].get(f"f{index}", {}).pop("off", None)
            self.fresh()
            self.choose(self.now)
        elif kind == "copia":
            self.kind.set("Todos")
            self.show_kinds()
            self.choose(value)
            self.tell("Copiado! Sua foto entrou no lugar da original. Arraste para acertar e troque os textos ao lado." if self.design.art and self.design.fields else
                      "Copiado! Sua foto entrou no lugar da original. Arraste para acertar." if self.design.art else
                      "Não achei um lugar certo para a foto, então ela ficou de fundo. Para usar o desenho do modelo, clique em O desenho e arraste a sua foto.", True)

    def fresh(self) -> None:
        self.thumbs.clear()
        self.draw_list()
        self.request()

    # -- prévia
    def request(self) -> None:
        if self.pending is None and not self.closed:
            self.pending = self.top.after(15, self.ask)

    def ask(self) -> None:
        self.pending = None
        width, height, margin = self.view.winfo_width(), self.view.winfo_height(), self.px(12)
        if width > 60:
            ratio = engine.SHAPES[self.shape.get()]
            wide = max(80, round(min(width - 2 * margin, (height - 2 * margin) * ratio)))
            self.wanted = (self.design, (wide, round(wide / ratio)), self.arguments())
            self.wake.set()

    def arguments(self) -> dict:
        return dict(texts=list(self.texts[self.now]), colors=self.colors.get(self.now), slots=dict(self.slots.get(self.now, {})), tweaks=deepcopy(self.tweaks.get(self.now, {})))

    def painter(self) -> None:
        """Desenha fora da janela: primeiro a prévia pedida por último, depois as miniaturas que faltam."""
        person, made = None, {}
        while not self.closed:
            wanted, self.wanted = self.wanted, None
            try:
                if wanted is not None:
                    design, size, more = wanted
                    cuts = list(self.small_cuts)
                    photos = list(self.small)
                    if design.cut and cuts[0] is None:
                        person = person or bust()
                        cuts[0] = person
                        if design.name in ("Título atrás de você", "Capa de revista", "Contorno de neon"):
                            photos[0] = self.stand(person)
                    board = engine.make(design, size, photos, cuts, **more)
                    self.events.put(("previa", (design.name, board.image, board.spots, board.words, board.parts)))
                    continue
                key = id(self.small[0]), id(self.small_cuts[0]), len(self.small)
                name = next((item for item in self.order if made.get(item) != key and item in self.designs), None)
                if name is not None:
                    made[name] = key
                    design, cuts, photos = self.designs[name], list(self.small_cuts), list(self.small)
                    if design.cut and cuts[0] is None:
                        person = person or bust()
                        cuts[0] = person
                        if design.name in ("Título atrás de você", "Capa de revista", "Contorno de neon"):
                            photos[0] = self.stand(person)
                    wide = self.mini
                    image = engine.make(design, (wide * 2, round(wide * 2.5)), photos, cuts).image.resize((wide, round(wide * 1.25)), Image.Resampling.LANCZOS)
                    self.events.put(("mini", (name, image)))
                    continue
            except Exception:
                self.detail = traceback.format_exc()
                if wanted is not None:
                    self.events.put(("aviso", "Não consegui desenhar este modelo. Escolha outro."))
                continue
            self.wake.wait(1)
            self.wake.clear()

    @staticmethod
    def stand(person: Image.Image) -> Image.Image:
        back = Image.linear_gradient("L").resize(person.size)
        made = Image.composite(Image.new("RGB", person.size, "#7aa7d9"), Image.new("RGB", person.size, "#d9c7a7"), back.transpose(Image.Transpose.FLIP_TOP_BOTTOM))
        made.paste(person, mask=person.getchannel("A"))
        return made

    def put(self, name: str, image: Image.Image, spots, words, parts=()) -> None:
        if name != self.now:
            return
        width, height = self.view.winfo_width(), self.view.winfo_height()
        left, top = (width - image.width) // 2, (height - image.height) // 2
        self.shown, self.spots, self.words, self.parts = (left, top, *image.size), spots, words, list(parts)
        if (cells := int(self.grid.get())):  # só na tela: a grade nunca vai para a arte salva
            image, step = image.copy(), image.width / cells
            veil = Image.new("L", image.size, 0)
            pen = ImageDraw.Draw(veil)
            for number in range(1, cells):
                pen.line((number * step, 0, number * step, image.height), fill=150 if number * 2 == cells else 80)
            for number in range(-int(image.height / 2 / step), int(image.height / 2 / step) + 1):  # sai do meio, para os dois lados ficarem iguais
                pen.line((0, image.height / 2 + number * step, image.width, image.height / 2 + number * step), fill=80 if number else 150)
            image.paste(Image.eval(image.convert("L"), lambda value: 0 if value > 127 else 255).convert("RGB"), (0, 0), veil)
        self.picture = ImageTk.PhotoImage(image, master=self.top)
        self.view.delete("all")
        self.view.create_image(left, top, anchor="nw", image=self.picture)
        self.marks()
        for side, at in getattr(self, "guides", ()) if self.drag else ():  # onde a peça grudou
            line = (left + at, top, left + at, top + image.height) if side == "x" else (left, top + at, left + image.width, top + at)
            self.view.create_line(*line, fill="#ff4fd8", tags="marca")

    def reshape(self) -> None:
        self.slots.pop(self.now, None)
        self.request()

    # -- arrastar a foto
    def spot_at(self, event):
        x, y = event.x - self.shown[0], event.y - self.shown[1]
        return next(((index, box) for index, box in reversed(self.spots) if box[0] <= x <= box[2] and box[1] <= y <= box[3]), None)

    def slot(self, index: int, box) -> tuple[float, float, float]:
        found = self.slots.setdefault(self.now, {}).get(index)
        if found is None:
            if self.person_moves(index):
                found = (1.0, .5, .5)
            else:
                board = engine.Board((10, 10), self.small, self.small_cuts, [], ("#000000",) * 3, {})
                found = (1.0, *board.middle(min(index, len(self.small) - 1), .42))
        return found

    def person_moves(self, index: int) -> bool:
        return index == 0 and self.design.cut and self.now not in ("Título atrás de você", "Capa de revista", "Contorno de neon")

    def press(self, event, inside: bool = False) -> None:
        """Botão esquerdo pega a peça; o direito, no modelo do zero, mexe na foto dentro da moldura dela."""
        self.view.focus_set()
        knob = next((name for name, (x, y) in getattr(self, "knobs", {}).items() if hypot(event.x - x, event.y - y) < self.px(11)), None)
        found = self.spot_at(event)
        self.moved, self.guides = False, ()
        piece = self.part_at(event)
        if not inside and (knob or piece):
            if not knob:
                self.select(piece)
            box = self.place()
            self.drag = ("peça", knob or "lugar", event.x, event.y, box, dict(self.tweak()))
            return
        if self.design.free and found:
            self.select(f"f{found[0]}")
        elif not inside:
            self.select(None)
        self.drag = found and (*found, event.x, event.y, self.slot(*found))

    def release(self, _event=None) -> None:
        drag, self.drag = self.drag, None
        if drag and drag[0] == "peça" and not self.moved and drag[1] == "lugar" and self.chosen:
            self.select(self.chosen, True)  # só clicou: já pode escrever
        self.past_key = None
        self.marks()

    def pull(self, event) -> None:
        """Arrasta, aumenta ou gira a peça escolhida."""
        _kind, how, x, y, box, old = self.drag
        if not box or not self.moved and hypot(event.x - x, event.y - y) < 4:
            return
        if not self.moved:
            self.moved = True
            self.remember()
        tweak, (left, top, wide, tall) = self.tweak(), self.shown
        middle = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        if how == "lugar":
            change = self.stick(box, (event.x - x, event.y - y), self.chosen)
            for side, by, center, room in (("x", change[0], middle[0], wide), ("y", change[1], middle[1], tall)):
                tweak[side] = old.get(side, 0) + (min(max(center + by, 0), room) - center) / room
        elif how == "tamanho":
            reach = lambda a, b: hypot(a - left - middle[0], b - top - middle[1])
            tweak["size"] = min(max(old.get("size", 1) * reach(event.x, event.y) / max(8, reach(x, y)), .2), 5)
        else:
            angle = old.get("turn", 0) - degrees(atan2(event.x - left - middle[0], middle[1] - (event.y - top)))
            angle += degrees(atan2(x - left - middle[0], middle[1] - (y - top)))
            angle = (angle + 180) % 360 - 180
            tweak["turn"] = 0 if abs(angle) < 3 else angle
        self.request()

    def move(self, event) -> None:
        if self.drag is None:
            return
        if self.drag[0] == "peça":
            self.pull(event)
            return
        if not self.moved:
            self.moved = True
            self.remember()
        index, box, x, y, (zoom, middle, high) = self.drag
        if self.person_moves(index):
            wide, tall, low = self.shown[2], self.shown[3], -.5
            place = middle - (event.x - x) / wide, high - (event.y - y) / tall
            place = min(max(place[0], low), 1 - low), min(max(place[1], low), 1 - low)
        else:
            photo = self.small[min(index, len(self.small) - 1)]
            room = box[2] - box[0], box[3] - box[1]
            scale = max(room[0] / photo.width, room[1] / photo.height) * zoom
            half = min(.5, room[0] / scale / photo.width / 2), min(.5, room[1] / scale / photo.height / 2)
            middle, high = min(max(middle, half[0]), 1 - half[0]), min(max(high, half[1]), 1 - half[1])
            place = (min(max(middle - (event.x - x) / scale / photo.width, half[0]), 1 - half[0]),
                     min(max(high - (event.y - y) / scale / photo.height, half[1]), 1 - half[1]))
        self.slots[self.now][index] = (zoom, *place)
        self.request()

    def wheel(self, event) -> str:
        by, found = 1.08 ** (event.delta / 120), self.spot_at(event)
        piece = self.part_at(event)
        if piece:
            self.select(piece)
            self.grow(by)
        elif found:
            self.remember("zoom")
            zoom, x, y = self.slot(*found)
            low = .4 if self.person_moves(found[0]) else 1.0
            self.slots[self.now][found[0]] = (min(max(zoom * by, low), 4.0), x, y)
            self.request()
        return "break"

    # -- fim
    def finish(self) -> None:
        design = self.design
        if self.busy:
            return
        if design.cut and self.cuts[0] is None:
            self.separate()
            return
        if len(self.photos) < self.need:
            self.hint()
            self.pick_photo(len(self.photos))
            return
        photos, cuts, size, more = list(self.photos), list(self.cuts), engine.size_of(self.shape.get()), self.arguments()
        memory = dict(photos=photos, cuts=cuts, files=list(self.files), texts=self.texts, colors=self.colors, tweaks=self.tweaks, slots=self.slots, name=self.now, shape=self.shape.get())
        done, used = self.done, self.files[:len(photos) if design.free else self.need]
        self.close()
        done(lambda: engine.make(design, size, photos, cuts, **more).image, used, memory)

    def close(self) -> None:
        self.closed = True
        self.wake.set()
        if self.pending is not None:
            self.top.after_cancel(self.pending)
            self.pending = None
        self.top.destroy()
