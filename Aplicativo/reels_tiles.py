"""As escolhas dos editores, no jeito do CapCut e do Clipchamp: desenho com nome embaixo, miniatura já com o
efeito e uma barrinha só para as escolhas curtas. Sem uma caixa em volta de cada opção."""
from __future__ import annotations

import math
import tkinter as tk
from tkinter import ttk

from PIL import Image, ImageDraw, ImageOps

import reels_theme as theme

# Símbolos da fonte do Windows. O resto (proporção, medidor, cor) é desenhado em ``draw``.
SIGNS = {"stop": 0xE71A, "none": 0xE711, "mic": 0xE720, "sound": 0xE767, "mute": 0xE74F, "clock": 0xE823, "pause": 0xE769, "back": 0xE72B,
         "next": 0xE72A, "forward": 0xE768, "link": 0xE71B, "picker": 0xEF3C, "area": 0xE799, "copy": 0xE8C8, "repeat": 0xE8EE, "pen": 0xE70F,
         "image": 0xEB9F, "images": 0xE8B9, "camera": 0xE722, "film": 0xE714, "eye": 0xE7B3, "hide": 0xE8B3, "search": 0xE71E,
         "font": 0xE8D3, "fill": 0xE740, "fit": 0xE73F, "half": 0xE793, "moon": 0xE708, "bolt": 0xE945, "sliders": 0xE9E9, "turn": 0xE7AD,
         "left": 0xE7A7, "right": 0xE7A6, "flip": 0xE8AB, "follow": 0xE81D, "zoom": 0xE8A3, "robot": 0xE950, "import": 0xE896, "pip": 0xE8AA,
         "brand": 0xE8EC, "fast": 0xEB9D, "voice": 0xE717, "list": 0xE8FD}
theme.GLYPHS.update(SIGNS)

# texto de sempre -> (desenho, nome curto). O texto inteiro vira a dica do mouse.
LOOK = {
    "Escolher só uma parte da tela": ("area", "Cortar área"), "Mostrar o vídeo inteiro": ("fill", "Tela inteira"), "Cancelar": ("none", "Cancelar"),
    "Tirar pausas": ("cut", "Tirar pausas"), "Salvar foto deste momento": ("camera", "Tirar foto"),
    "Congelar aqui": ("pause", "Congelar"), "Descongelar": ("forward", "Descongelar"), "Usar em todos os pedaços": ("copy", "Usar em tudo"),
    "Ao contrário": ("back", "Ao contrário"), "Do jeito normal": ("next", "Normal"),
    "Escolher música…": ("music", "Escolher"), "Tirar música": ("delete", "Tirar"), "Gravar minha voz": ("mic", "Gravar"), "Gravar de novo": ("mic", "De novo"),
    "Parar": ("stop", "Parar"), "Ouvir": ("sound", "Ouvir"), "Apagar a voz": ("delete", "Apagar"), "Colocar aqui": ("add", "Colocar"),
    "Meu som…": ("folder", "Meu som"), "Ouvir antes": ("sound", "Ouvir"), "Pôr no vídeo": ("add", "Pôr no vídeo"), "Parar de ouvir": ("stop", "Parar"),
    "Ouvir um trecho": ("sound", "Ouvir"), "Tirar": ("delete", "Tirar"), "Mudar o som": ("sliders", "Mudar o som"),
    "Adicionar texto": ("add", "Novo texto"), "Começar aqui": ("before", "Começa aqui"), "Sumir aqui": ("after", "Some aqui"),
    "Começa aqui": ("before", "Começa aqui"), "Termina aqui": ("after", "Termina aqui"), "Mais letras…": ("font", "Mais letras"),
    "Outra cor…": ("palette", "Outra cor"), "Seguir o que está aqui": ("follow", "Seguir"), "Parar de seguir": ("stop", "Parar de seguir"),
    "Apagar este texto": ("delete", "Apagar"), "Apagar esta figurinha": ("delete", "Apagar"), "Apagar": ("delete", "Apagar"),
    "Escrever o que eu falo": ("captions", "Criar com IA"), "Escrever de novo": ("captions", "Criar de novo"), "Cobrir palavrões…": ("mute", "Palavrões"),
    "Corrigir as frases…": ("pen", "Corrigir"), "Aparência": ("letters", "Aparência"),
    "Escolher vídeo…": ("film", "Escolher"), "Tirar a telinha": ("delete", "Tirar"),
    "Começa assim": ("before", "Começa assim"), "Termina assim": ("after", "Termina assim"), "Sem movimento neste pedaço": ("none", "Sem mover"),
    "Escolher a cor no vídeo": ("picker", "Pegar a cor"), "Escolher foto…": ("image", "Escolher foto"),
    "Copiar estilo de uma foto": ("image", "Copiar de foto"), "Usar a foto do link copiado": ("link", "Copiar de link"), "Copiar estilo de um link": ("link", "Copiar de link"),
    "Repetir a última edição": ("repeat", "Repetir última"), "Salvar meus ajustes como filtro": ("save", "Salvar filtro"),
    "Trazer filtros do Lightroom": ("import", "Do Lightroom"), "Copiar filtro de duas fotos": ("images", "De 2 fotos"), "Apagar este filtro": ("delete", "Apagar filtro"),
    "Preencher": ("fill", "Preencher"), "Caber inteiro": ("fit", "Caber"), "Caber inteira": ("fit", "Caber"), "Girar": ("turn", "Girar"),
    "Espelhar": ("flip", "Espelhar"), "Esquerda": ("left", "Esquerda"), "Direita": ("right", "Direita"), "Voltar ao original": ("undo", "Original"),
    "Juntar outro vídeo": ("add", "Juntar vídeo"), "Nitidez": ("magic", "Nitidez"), "2x maior": ("zoom", "2x maior"), "4x maior": ("zoom", "4x maior"),
    "Escolher as fotos": ("images", "Escolher fotos"), "Automático": ("magic", "Automático"), "Recortar de novo": ("refresh", "De novo"),
    "Trocar a foto do fundo": ("image", "Trocar foto"), "Tirar esta": ("delete", "Apagar"), "Minha marca": ("brand", "Minha marca"),
    "Mudar marca…": ("pen", "Mudar marca"), "Sua imagem ou logo…": ("image", "Imagem"), "Imagem ou logo…": ("image", "Imagem"),
    "Esconder rosto, placa ou nome": ("hide", "Esconder"), "Procurar figurinhas…": ("search", "Procurar"), "Emoji…": ("sticker", "Emoji"),
    "Pôr luz com IA": ("magic", "Luz com IA"), "Tirar esta luz": ("delete", "Tirar luz"), "Fazer montagem…": ("grid", "Montagem"),
    "Zerar ajustes": ("undo", "Zerar"), "Esconder rostos com IA": ("person", "Esconder com IA"), "Escrever a legenda à mão": ("pen", "Escrever à mão"),
    "Escrever o que falta": ("captions", "O que falta"),
    # escolhas
    "Original": ("none", "Original"), "9:16": ("ratio:9:16", "9:16"), "4:5": ("ratio:4:5", "4:5"), "1:1": ("ratio:1:1", "1:1"), "16:9": ("ratio:16:9", "16:9"),
    "Borrado": ("half", "Borrado"), "Desfocado": ("half", "Borrado"), "Preto": ("dot:#000000", "Preto"), "Branco": ("dot:#ffffff", "Branco"),
    "Uma cor": ("palette", "Uma cor"), "Uma foto": ("image", "Uma foto"), "Foto desfocada": ("half", "Foto borrada"),
    "Normal ": ("voice", "Normal"), "Mais grossa": ("down", "Grossa"), "Mais fina": ("up", "Fina"), "Robô": ("robot", "Robô"), "Com eco": ("sound", "Eco"),
    "Seca": ("cut", "Direto"), "Suave": ("half", "Suave"), "Escurecer": ("moon", "Escurecer"), "Clarear": ("light", "Clarear"),
    "Deslizar": ("next", "Deslizar"), "Zoom": ("zoom", "Zoom"), "Cor": ("palette", "Cor"), "Outra foto": ("image", "Outra foto"), "Sem fundo": ("eraser", "Sem fundo"),
    "Natural": ("light", "Natural"), "Mais vida": ("palette", "Mais vida"), "Cinema": ("film", "Cinema"),
    "Vermelho": ("dot:#ff4d4d", "Vermelho"), "Laranja": ("dot:#ff9a3c", "Laranja"), "Amarelo": ("dot:#ffd43b", "Amarelo"), "Verde": ("dot:#51cf66", "Verde"),
    "Azul": ("dot:#4dabf7", "Azul"), "Roxo": ("dot:#a86bff", "Roxo"),
    "Clicar": ("follow", "Clicar"), "Varinha": ("magic", "Varinha"), "Devolver": ("undo", "Devolver"),
    "Apagar mancha": ("eraser", "Mancha"), "Iluminar um lugar": ("light", "Iluminar")}


def draw(name: str, color: str, size: int) -> Image.Image:
    """Desenhos que a fonte não tem: "ratio:9:16" e "dot:#ff0000"."""
    k = 4
    image = Image.new("RGBA", (size * k, size * k), (0, 0, 0, 0))
    pen, big, line = ImageDraw.Draw(image), size * k, max(k, round(size * k / 14))
    kind, _, rest = name.partition(":")
    if kind == "ratio":
        wide, tall = (int(part) for part in rest.split(":"))
        scale = big * .86 / max(wide, tall)
        w, h = wide * scale / 2, tall * scale / 2
        pen.rounded_rectangle((big / 2 - w, big / 2 - h, big / 2 + w, big / 2 + h), big * .08, outline=color, width=line)
    else:
        edge = big * .1
        pen.ellipse((edge, edge, big - edge, big - edge), fill=rest, outline="#80808a", width=max(1, line // 2))
    return image.resize((size, size), Image.Resampling.LANCZOS)


theme.DRAWN = draw


def split(text: str, most: int = 12) -> str:
    """Nome comprido vai para a segunda linha no espaço do meio."""
    spots = [index for index, letter in enumerate(text) if letter == " "]
    if len(text) <= most or not spots:
        return text
    at = min(spots, key=lambda index: abs(index - len(text) / 2))
    return text[:at] + "\n" + text[at + 1:]


def pictures(widget, name: str) -> tuple:
    plain, off, on = (theme.icon(widget, name, color, 20) for color in ("TEXT", "DISABLED", "ACCENT_MARK"))
    return (plain, "disabled", off, "selected", on) if plain is not None else ("",)


class Tool(ttk.Button):
    """Uma ação: desenho em cima e nome curto embaixo. Trocar o texto troca o desenho."""

    def __init__(self, parent, text: str, action, tip: str = ""):
        self.tip = tip
        super().__init__(parent, command=action, style="Bg.Tool.TButton", compound="top", cursor="hand2")
        self.configure(text=text)
        theme.tooltip(self, lambda: self.hint)

    def configure(self, cnf=None, **options):
        text = options.get("text")
        if text is not None:
            picture, short = LOOK.get(text, ("add", text))
            self.hint = self.tip or (text.rstrip("…") if short not in (text, text.rstrip("…")) else "")
            options.update(text=split(short, 13), image=pictures(self, picture))
        return super().configure(cnf, **options) if cnf is not None else super().configure(**options)

    config = configure


def tools(parent, items, columns: int = 3) -> list[Tool]:
    """Ações lado a lado. ``items``: (texto, ação[, dica])."""
    made = []
    for index, (text, action, *tip) in enumerate(items):
        button = Tool(parent, text, action, *tip)
        button.grid(row=index // columns, column=index % columns, sticky="nsew", padx=1, pady=1)
        made.append(button)
    for column in range(columns):
        parent.grid_columnconfigure(column, weight=1, uniform="tools")
    return made


def choices(parent, options, variable, action) -> list:
    """Escolhas curtas viram uma barrinha só; as que têm desenho viram quadradinhos. ``options``: [(nome, valor)]."""
    names = [name for name, _value in options]
    if not all(name in LOOK for name in names):
        bar = Bar(parent, options, variable, action)
        bar.pack(fill="x")
        return [bar]
    columns, made = (4 if len(names) == 4 or len(names) > 6 else 5 if len(names) == 5 and all(len(LOOK[n][1]) < 9 for n in names) else
                     2 if len(names) == 2 else 3), []
    for index, (name, value) in enumerate(options):
        picture, short = LOOK[name]
        tile = ttk.Radiobutton(parent, text=split(short, 9 if columns > 3 else 13), value=value, variable=variable, command=action, cursor="hand2",
                               style="Bg.Tile.TRadiobutton", compound="top", image=pictures(parent, picture))
        tile.grid(row=index // columns, column=index % columns, sticky="nsew", padx=1, pady=1)
        parent.grid_columnconfigure(index % columns, weight=1, uniform="tiles")
        made.append(tile)
    return made


class Drawn(tk.Canvas):
    """Canvas que liga e desliga do mesmo jeito que os botões do ttk."""

    def state(self, words):
        self.configure(state="disabled" if "disabled" in words else "normal")


class Bar(Drawn):
    """Uma barrinha só, com a parte escolhida acesa (Não, Pouco, Médio, Forte)."""

    def __init__(self, parent, options, variable, action):
        self.options, self.variable, self.action, self.near = list(options), variable, action, -1
        self.p = theme.apply(parent).p
        super().__init__(parent, height=self.p(32), bg=theme.BG, highlightthickness=0, takefocus=True, cursor="hand2")
        self.watch = variable.trace_add("write", lambda *_rest: self.winfo_exists() and self.paint())
        for event, job in (("<Configure>", lambda _e: self.paint()), ("<<ReelsTheme>>", lambda _e: self.paint()), ("<Button-1>", self.click),
                           ("<Motion>", lambda e: self.over(self.at(e.x))), ("<Leave>", lambda _e: self.over(-1)),
                           ("<FocusIn>", lambda _e: self.paint()), ("<FocusOut>", lambda _e: self.paint()),
                           ("<Left>", lambda _e: self.step(-1)), ("<Right>", lambda _e: self.step(1))):
            self.bind(event, job)

    def configure(self, cnf=None, **options):
        made = super().configure(cnf, **options)
        if "state" in options:
            self.paint()
        return made

    def at(self, x: int) -> int:
        return min(len(self.options) - 1, max(0, int(x / max(1, self.winfo_width()) * len(self.options))))

    def over(self, index: int) -> None:
        if index != self.near:
            self.near = index
            self.paint()

    def index(self) -> int:
        now = str(self.variable.get())
        return next((place for place, (_name, value) in enumerate(self.options) if str(value) == now), -1)

    def step(self, way: int) -> None:
        self.pick(min(len(self.options) - 1, max(0, self.index() + way)))

    def click(self, event) -> None:
        self.focus_set()
        self.pick(self.at(event.x))

    def pick(self, index: int) -> None:
        if self["state"] != "disabled":
            self.variable.set(self.options[index][1])
            self.action()

    def paint(self) -> None:
        wide, high, k = self.winfo_width(), self.winfo_height(), 3
        if wide < 20:
            return
        off, each, edge = self["state"] == "disabled", wide / len(self.options), self.p(3)
        image = Image.new("RGB", (wide * k, high * k), theme.BG)
        pen = ImageDraw.Draw(image)
        pen.rounded_rectangle((0, 0, wide * k - 1, high * k - 1), self.p(8) * k, fill=theme.INPUT,
                              outline=theme.EDGE if self.focus_get() is self else theme.BORDER, width=k)
        chosen = self.index()
        if chosen >= 0:
            pen.rounded_rectangle(((chosen * each + edge) * k, edge * k, ((chosen + 1) * each - edge) * k, (high - edge) * k), self.p(6) * k,
                                  fill=theme.RAISED if off else theme.ACCENT)
        self.picture = theme.photo(self, image.resize((wide, high), Image.Resampling.LANCZOS))
        self.delete("all")
        super().configure(bg=theme.BG)
        self.create_image(0, 0, anchor="nw", image=self.picture)
        for place, (name, _value) in enumerate(self.options):
            color = theme.DISABLED if off else "#ffffff" if place == chosen else theme.TEXT if place == self.near else theme.MUTED
            self.create_text((place + .5) * each, high / 2, text=name, fill=color, font=theme.BODY)


class Gallery(Drawn):
    """Miniaturas com o efeito já aplicado e o nome embaixo. ``render(valor, imagem)`` devolve a imagem pronta."""

    def __init__(self, parent, options, variable, action, render, columns: int = 3):
        self.variable, self.action, self.render, self.columns = variable, action, render, columns
        self.options, self.source, self.key, self.shown, self.later = [], None, None, {}, None
        self.p = theme.apply(parent).p
        super().__init__(parent, height=10, bg=theme.BG, highlightthickness=0, cursor="hand2")
        variable.trace_add("write", lambda *_rest: self.winfo_exists() and self.mark())
        self.bind("<Configure>", lambda _e: self.lay())
        self.bind("<<ReelsTheme>>", lambda _e: self.lay())
        self.bind("<Button-1>", self.click)
        self.fill(options)

    def fill(self, options) -> None:
        options = list(options)
        if options != self.options:
            self.options, self.shown = options, {}
            self.lay()

    def show(self, image: Image.Image | None, key) -> None:
        """Um quadro novo do vídeo. Só refaz quando ele muda e a lista está à vista."""
        if image is not None and key != self.key and self.winfo_ismapped():
            self.key, self.source, self.shown = key, image, {}
            self.lay()

    def size(self) -> tuple[int, int, int]:
        gap = self.p(8)
        wide = max(20, (self.winfo_width() - gap * (self.columns - 1)) // self.columns)
        return wide, round(wide * .72), gap

    def spot(self, index: int) -> tuple[int, int]:
        wide, high, gap = self.size()
        return index % self.columns * (wide + gap), index // self.columns * (high + self.p(28)) + 2

    def lay(self) -> None:
        if self.winfo_width() < 40:
            return
        super().configure(bg=theme.BG, height=(len(self.options) + self.columns - 1) // self.columns * (self.size()[1] + self.p(28)) + 4)
        self.delete("all")
        wide, high, _gap = self.size()
        for index, (name, _value) in enumerate(self.options):
            x, y = self.spot(index)
            self.create_image(x, y, anchor="nw", tags=f"foto{index}", image=self.shown.get(index, ""))
            self.create_text(x + wide / 2, y + high + self.p(11), text=name if len(name) < 17 else name[:15] + "…", fill=theme.TEXT,
                             font=(theme.FONT, 9), tags=f"nome{index}")
        self.mark()
        if self.later is None:
            self.later = self.after(15, self.next)

    def next(self) -> None:
        """Uma miniatura por vez: a janela não trava."""
        self.later = None
        index = next((place for place in range(len(self.options)) if place not in self.shown), None)
        if index is None:
            return
        wide, high, _gap = self.size()
        source = self.source or Image.linear_gradient("L").convert("RGB")
        try:
            image = self.render(self.options[index][1], ImageOps.fit(source, (wide * 2, high * 2), Image.Resampling.BILINEAR)).convert("RGB")
        except Exception:  # um efeito que falhe não derruba a lista
            image = source
        k = 3
        mask = Image.new("L", (wide * k, high * k))
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, wide * k - 1, high * k - 1), self.p(7) * k, fill=255)
        made = Image.new("RGB", (wide, high), theme.BG)
        made.paste(ImageOps.fit(image, (wide, high), Image.Resampling.BILINEAR), mask=mask.resize((wide, high), Image.Resampling.LANCZOS))
        self.shown[index] = theme.photo(self, made)
        self.itemconfigure(f"foto{index}", image=self.shown[index])
        self.later = self.after(10, self.next)

    def mark(self) -> None:
        self.delete("marca")
        wide, high, _gap = self.size()
        for index, (_name, value) in enumerate(self.options):
            chosen = str(value) == str(self.variable.get())
            self.itemconfigure(f"nome{index}", fill=theme.ACCENT_MARK if chosen else theme.TEXT)
            if chosen:
                x, y = self.spot(index)
                r, a, b, c, d = self.p(8), x - 1, y - 1, x + wide, y + high
                points = [point for cx, cy, start in ((c - r, b + r, -90), (c - r, d - r, 0), (a + r, d - r, 90), (a + r, b + r, 180))
                          for angle in range(start, start + 91, 15)
                          for point in (cx + r * math.cos(math.radians(angle)), cy + r * math.sin(math.radians(angle)))]
                self.create_polygon(points, outline=theme.ACCENT_MARK, fill="", width=self.p(2.5), tags="marca")

    def click(self, event) -> None:
        wide, high, gap = self.size()
        index = int(event.y // (high + self.p(28))) * self.columns + min(self.columns - 1, int(event.x // (wide + gap)))
        if self["state"] != "disabled" and 0 <= index < len(self.options):
            self.variable.set(self.options[index][1])
            self.action()


def fold(parent, title: str, opened: bool = False) -> tk.Frame:
    """Um assunto que abre no clique: linha fina, nome à esquerda e setinha à direita."""
    p = theme.apply(parent).p
    whole = tk.Frame(parent, bg=theme.BG)
    whole.pack(fill="x", pady=(p(8), 0))
    tk.Frame(whole, bg=theme.BORDER, height=1).pack(fill="x")
    head = tk.Frame(whole, bg=theme.BG, cursor="hand2", takefocus=True)
    head.pack(fill="x")
    name = tk.Label(head, text=title, bg=theme.BG, fg=theme.TEXT, font=theme.BOLD, anchor="w", bd=0)
    name.pack(side="left", pady=p(8))
    arrow = tk.Label(head, bg=theme.BG, bd=0)
    arrow.pack(side="right", padx=p(4))
    box = tk.Frame(whole, bg=theme.BG)

    def show(now: bool) -> None:
        box.pack(fill="x", pady=(0, p(8))) if now else box.pack_forget()
        arrow.configure(image=theme.icon(head, "close" if now else "open", "MUTED", 12) or "")

    for part in (head, name, arrow):
        part.bind("<Button-1>", lambda _event: show(not box.winfo_manager()))
    head.bind("<Return>", lambda _event: show(not box.winfo_manager()))
    show(opened)
    return box
