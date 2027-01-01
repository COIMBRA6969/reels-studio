"""Temas claro e escuro do Reels Studio: cores, fontes, estilos ttk e pequenos componentes.

Tudo e desenhado localmente (PIL + ttk). As medidas em pixels passam por px() para
acompanhar a escala do Windows (100%, 125%, 150%). A troca de tema repinta as
janelas abertas no lugar, sem recriar nada.
"""

from __future__ import annotations

import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Thread
import tkinter as tk
from tkinter import ttk

from PIL import Image, ImageDraw, ImageTk

APP_DIR = Path(__file__).resolve().parent

# As duas paletas. O vermelho de destaque fica só nas linhas ACCENT*.
# Cada cor é única dentro da paleta: é assim que a troca de tema sabe o que repintar.
PALETTES = {
    "escuro": dict(
        BG="#0c0c0f", CARD="#151518", RAISED="#222227", HOVER="#2e2e35", PRESSED="#1b1b1f",
        INPUT="#0f0f12", BORDER="#2a2a30", EDGE="#55555e", TEXT="#f5f5f7", MUTED="#b4b4bc",
        DISABLED="#6e6e77", SELECTED_TAB="#26262b",
        ACCENT="#d92d2d", ACCENT_HOVER="#e03333", ACCENT_PRESSED="#bb2323", ACCENT_MARK="#ff3b3b",
        ACCENT_SOFT="#2e1719", ON_ACCENT="#fefefe", ACCENT_OFF="#3a2023", ON_ACCENT_OFF="#a58c8e",
        RING="#ffa3a3", ERROR="#ffc247", GOOD="#62d392", KNOB="#c9c9d0"),
    "claro": dict(
        BG="#e9eaee", CARD="#ffffff", RAISED="#e4e5ea", HOVER="#d8d9e0", PRESSED="#cbccd5",
        INPUT="#f8f8fa", BORDER="#cfd0d8", EDGE="#84858f", TEXT="#15161a", MUTED="#4d4f59",
        DISABLED="#94969f", SELECTED_TAB="#fdfdff",
        ACCENT="#d6371b", ACCENT_HOVER="#c53016", ACCENT_PRESSED="#a82811", ACCENT_MARK="#ff4d2e",
        ACCENT_SOFT="#ffe3dc", ON_ACCENT="#fffefd", ACCENT_OFF="#f3cbc3", ON_ACCENT_OFF="#86554c",
        RING="#8f1f0c", ERROR="#835000", GOOD="#12663a", KNOB="#6a6c76"),
}
# Outras cores de destaque: só as linhas ACCENT* e RING mudam. Na ordem de _ACCENT, escuro e claro.
_ACCENT = ("ACCENT", "ACCENT_HOVER", "ACCENT_PRESSED", "ACCENT_MARK", "ACCENT_SOFT", "ACCENT_OFF", "ON_ACCENT_OFF", "RING")
ACCENTS = {"vermelho": "Vermelho", "azul": "Azul", "roxo": "Roxo", "rosa": "Rosa", "verde": "Verde"}
_TINTS = {
    "azul": {"escuro": "#2563eb #2f6cf0 #1d4fc4 #5b9bff #152238 #1d2b47 #8c9ab5 #a9c8ff",
             "claro": "#1d5fd8 #1a54c2 #1545a0 #2f7bff #dde8ff #c5d5f5 #4f6187 #0d3a8f"},
    "roxo": {"escuro": "#7c3aed #8545f2 #662ac9 #a978ff #231a38 #2c2245 #9a8fb3 #cdb4ff",
             "claro": "#6d33d6 #602bc0 #4f229f #8b4dff #eae0ff #d6c8f5 #645688 #43188f"},
    "rosa": {"escuro": "#d0246f #da2f7a #ab1c5a #ff5fa2 #331623 #40202e #a98c98 #ffb0d0",
             "claro": "#c9206a #b51b5e #95154c #f53d8b #ffe0ed #f3c8d9 #864f66 #8a0f45"},
    "verde": {"escuro": "#167f40 #18873f #11652f #3fcf74 #12271a #1a3323 #8aa393 #9be8b6",
              "claro": "#15763a #126832 #0f5629 #1f9d50 #d9f3e2 #bfe3cc #4a6f58 #0b4a22"},
}
_PLAIN = {mode: dict(colors) for mode, colors in PALETTES.items()}


def _dye(name: str) -> None:
    for mode, colors in PALETTES.items():
        colors.update(_PLAIN[mode])
        if name in _TINTS:
            colors.update(zip(_ACCENT, _TINTS[name][mode].split()))


for _name in ACCENTS:
    _dye(_name)
    assert all(len(set(colors.values())) == len(colors) for colors in PALETTES.values()), _name
_dye("vermelho")
DEFAULT_MODE = "escuro"
MODE = DEFAULT_MODE
globals().update(PALETTES[MODE])

FONT = "Segoe UI"
BODY = (FONT, 10)
BOLD = (FONT, 10, "bold")
SUBTITLE = (FONT, 12, "bold")
TITLE = (FONT, 16, "bold")

COLOR_OPTIONS = ("background", "foreground", "activebackground", "activeforeground", "highlightbackground",
                 "highlightcolor", "insertbackground", "selectbackground", "selectforeground",
                 "disabledforeground", "disabledbackground", "readonlybackground", "selectcolor", "troughcolor")


def scale(widget) -> float:
    return max(1.0, widget.winfo_fpixels("1i") / 96.0)


def px(widget, value: float) -> int:
    return round(value * scale(widget))


def rounded(width, height, radius, fill, outline=None, line=1) -> Image.Image:
    """Retangulo arredondado com bordas suaves. Só o molde pequeno é suavizado; o resto é esticado."""
    side = 2 * radius + 3
    if width <= side or height <= side:
        return _smooth(width, height, radius, fill, outline, line)
    mold = _smooth(side, side, radius, fill, outline, line)
    image = Image.new("RGBA", (width, height))
    cut = radius + 1

    def spans(total):
        return (0, cut, 0, cut), (cut, cut + 1, cut, total - cut), (side - cut, side, total - cut, total)

    for x0, x1, left, right in spans(width):
        for y0, y1, top, bottom in spans(height):
            piece = mold.crop((x0, y0, x1, y1)).resize((right - left, bottom - top), Image.NEAREST)
            image.paste(piece, (left, top))
    return image


def _smooth(width, height, radius, fill, outline, line) -> Image.Image:
    k = 4
    image = Image.new("RGBA", (width * k, height * k), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((0, 0, width * k - 1, height * k - 1), radius * k, fill=outline or fill)
    if outline:
        inset = max(1, round(line * k))
        draw.rounded_rectangle((inset, inset, width * k - 1 - inset, height * k - 1 - inset),
                               max(0, radius * k - inset), fill=fill)
    return image.resize((width, height), Image.LANCZOS)


def flatten(image: Image.Image, background: str) -> Image.Image:
    """Cola a imagem sobre a cor de fundo. Sem transparência o Tk não precisa ler a tela para misturar."""
    base = Image.new("RGBA", image.size, background)
    base.alpha_composite(image)
    return base


def photo(widget, image: Image.Image) -> ImageTk.PhotoImage:
    return ImageTk.PhotoImage(image, master=widget)


def icon_path(root_folder: Path | None = None) -> Path | None:
    name = f"reels_studio_{MODE}.ico"
    folders = [APP_DIR] + ([Path(root_folder) / "Aplicativo", Path(root_folder)] if root_folder else [])
    for candidate in (name, "reels_studio.ico"):
        for folder in folders:
            if (folder / candidate).is_file():
                return folder / candidate
    return None


def logo(widget, size: int) -> ImageTk.PhotoImage:
    path = icon_path()
    if path is not None:
        try:
            with Image.open(path) as image:
                if hasattr(image, "ico"):
                    image = image.ico.getimage(max(image.ico.sizes()))
                return photo(widget, image.convert("RGBA").resize((size, size), Image.LANCZOS))
        except (OSError, ValueError):
            pass
    return photo(widget, rounded(size, size, size // 4, "#1a1a1e"))


# ---------- ícones de linha ----------
# Desenhados com a fonte de ícones que vem no Windows. Sem ela, os botões ficam só com o texto.
GLYPHS = {"home": 0xE80F, "script": 0xE70F, "video": 0xE714, "library": 0xE8F1, "idea": 0xEA80, "photo": 0xEB9F,
          "cut": 0xE8C6, "settings": 0xE713, "record": 0xE7C8, "add": 0xE710, "play": 0xE768, "delete": 0xE74D,
          "rename": 0xE8AC, "folder": 0xE8B7, "refresh": 0xE72C, "undo": 0xE7A7, "sticker": 0xE76E,
          "share": 0xE72D, "check": 0xE73E, "music": 0xE8D6, "save": 0xE74E, "up": 0xE74A, "down": 0xE74B,
          "picture": 0xE91B, "compare": 0xE89A, "screen": 0xE7F4, "calendar": 0xE787,
          "magic": 0xE734, "light": 0xE706, "person": 0xE77B, "crop": 0xE7A8, "letters": 0xE8D2, "eraser": 0xE75C, "grid": 0xE80A,
          "captions": 0xE7F0, "palette": 0xE790, "effects": 0xE81E, "speed": 0xEC4A, "before": 0xE892, "after": 0xE893, "open": 0xE70D, "close": 0xE70E}
_FONTS: dict = {}
DRAWN = None


def glyph(name: str, color: str, size: int, gap: int = 0) -> Image.Image | None:
    """Ícone de `size` pixels com um respiro de `gap` à direita; None se a fonte faltar."""
    from PIL import ImageFont

    if name not in GLYPHS:  # reels_tiles desenha o que a fonte não tem
        image = Image.new("RGBA", (size + gap, size), (0, 0, 0, 0))
        image.paste(DRAWN(name, color, size), (0, 0))
        return image
    if size not in _FONTS:
        try:
            path = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "segmdl2.ttf"
            _FONTS[size] = ImageFont.truetype(str(path), size)
        except OSError:
            _FONTS[size] = None
    if _FONTS[size] is None:
        return None
    image = Image.new("RGBA", (size + gap, size), (0, 0, 0, 0))
    ImageDraw.Draw(image).text((size / 2, size / 2), chr(GLYPHS[name]), font=_FONTS[size], fill=color, anchor="mm")
    return image


def icon(widget, name: str, color: str = "TEXT", size: int = 16, gap: int = 0):
    """Imagem do ícone para o Tk, na cor do tema (muda junto com ele)."""
    theme = apply(widget)
    key = (name, color, size, gap)
    if key not in theme.icons:
        real, space = theme.p(size), theme.p(gap)
        if glyph(name, TEXT, real, space) is None:
            theme.icons[key] = None
        else:
            theme.icons[key] = theme.keep(lambda: glyph(name, globals()[color], real, space))
    return theme.icons[key]


def iconed(button, name: str, color: str = "TEXT", size: int = 15) -> None:
    """Põe o ícone antes do texto do botão; apagado junto com ele."""
    gap = 7 if str(button.cget("text")) else 0
    picture = icon(button, name, color, size, gap)
    if picture is None:
        return
    off = icon(button, name, "ON_ACCENT_OFF" if color == "ON_ACCENT" else "DISABLED", size, gap)
    button.configure(image=(picture, "disabled", off), compound="left" if gap else "image")


# ---------- preferência ----------
def preference_path(root_folder: Path) -> Path:
    folder = Path(root_folder) / "Aplicativo"
    return (folder if folder.is_dir() else Path(root_folder)) / "reels_tema.json"


def load_preference(root_folder: Path) -> str:
    try:  # a cor de destaque vale antes da primeira janela
        _dye(json.loads(preference_path(root_folder).with_name("reels_ajustes.json").read_text(encoding="utf-8")).get("destaque", ""))
        globals().update(PALETTES[MODE])
    except (OSError, ValueError, AttributeError):
        pass
    try:
        mode = json.loads(preference_path(root_folder).read_text(encoding="utf-8"))["tema"]
        return mode if mode in PALETTES else DEFAULT_MODE
    except (OSError, ValueError, KeyError, TypeError):
        return DEFAULT_MODE


def save_preference(root_folder: Path, mode: str) -> None:
    target = preference_path(root_folder)
    partial = None
    try:
        with tempfile.NamedTemporaryFile("w", prefix=".tema_", suffix=".part", dir=target.parent,
                                         delete=False, encoding="utf-8") as output:
            partial = Path(output.name)
            json.dump({"tema": mode}, output)
        os.replace(partial, target)
    except OSError:
        if partial is not None:
            try:
                partial.unlink(missing_ok=True)
            except OSError:
                pass


# ---------- atalho da Área de Trabalho ----------
def desktop_folder() -> Path | None:
    if sys.platform != "win32":
        return None
    guid = (ctypes.c_byte * 16).from_buffer_copy(
        bytes.fromhex("3accbfb42cdb4c42b0297fe99a87c641"))  # FOLDERID_Desktop
    result = ctypes.c_wchar_p()
    if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(result)):
        return None
    try:
        return Path(result.value)
    finally:
        ctypes.windll.ole32.CoTaskMemFree(result)


_SHORTCUT_SCRIPT = """
$ErrorActionPreference='Stop'
$link=(New-Object -ComObject WScript.Shell).CreateShortcut($env:REELS_LNK)
if (($link.TargetPath + ' ' + $link.Arguments).ToLowerInvariant().Contains($env:REELS_APP.ToLowerInvariant())) {
  $link.IconLocation = $env:REELS_ICON + ',0'
  $link.Save()
}
"""


def update_shortcut_icon(icon: Path, app: Path, link: Path | None = None) -> bool:
    """Troca só o ícone do atalho "Reels Studio" que já existe e aponta para este app."""
    try:
        if link is None:
            desktop = desktop_folder()
            link = desktop / "Reels Studio.lnk" if desktop else None
        if link is None or not Path(link).is_file() or not Path(icon).is_file():
            return False
        environment = dict(os.environ, REELS_LNK=str(link), REELS_APP=str(app), REELS_ICON=str(icon))
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _SHORTCUT_SCRIPT],
                       env=environment, stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=40,
                       creationflags=subprocess.CREATE_NO_WINDOW)
        shell = ctypes.windll.shell32
        shell.SHChangeNotify.argtypes = [ctypes.c_long, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
        shell.SHChangeNotify(0x00002000, 0x0005, ctypes.c_wchar_p(str(link)), None)  # item atualizado
        shell.SHChangeNotify(0x08000000, 0x0000, None, None)  # ícones
        return True
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def update_shortcut_async(icon: Path, app: Path) -> None:
    Thread(target=update_shortcut_icon, args=(icon, app), daemon=True).start()


class _Theme:
    def __init__(self, root):
        self.root = root
        self.images = []
        self.icons = {}
        self.icon = None
        self.mode = MODE
        self.style = ttk.Style(root)
        self.style.theme_use("clam")
        self.s = scale(root)
        self.painting = False
        self.build()

    def p(self, value):
        return round(value * self.s)

    def keep(self, draw):
        """Guarda a imagem junto com a receita, para redesenhar quando o tema mudar."""
        picture = photo(self.root, draw())
        self.images.append((picture, draw))
        return picture

    def box(self, name, states, radius, size=96, bg="CARD"):
        """Elemento ttk esticavel. states = [(estado, nome_da_cor, nome_da_borda, espessura)]."""
        r = self.p(radius)
        side = max(self.p(size), 2 * r + 4)

        def make(fill, edge, line):
            def draw():
                if not edge and globals()[fill] == globals()[bg]:  # igual ao fundo: liso, sem marcas nos cantos
                    return Image.new("RGBA", (side, side), globals()[bg])
                return flatten(rounded(side, side, r, globals()[fill], globals()[edge] if edge else None,
                                       self.p(line) or 1), globals()[bg])
            return draw

        pictures = [(state, self.keep(make(fill, edge, line))) for state, fill, edge, line in states]
        self.style.element_create(name, "image", pictures[-1][1],
                                  *[(state, img) for state, img in pictures[:-1]],
                                  border=r + 1, padding=0, sticky="nsew", width=2 * r + 2, height=2 * r + 2)

    def button_layout(self, style, element, kind="Button"):
        self.style.layout(style, [(element, {"sticky": "nsew", "children": [
            (f"{kind}.padding", {"sticky": "nsew", "children": [(f"{kind}.label", {"sticky": "nsew"})]})]})])

    def button(self, style, fill, hover, pressed, disabled, edge=None, *, fg="TEXT", fg_disabled="DISABLED",
               font=BOLD, padding=(14, 7), bg="CARD"):
        element = "R" + style.replace(".", "_")
        if not self.painting:
            self.box(element, [("disabled", disabled, None, 1), ("pressed", pressed, edge, 1),
                               ("focus", fill, "RING", 2), ("active", hover, edge, 1), ("", fill, edge, 1)], 9, 72, bg)
            self.button_layout(style, element)
        self.style.configure(style, font=font, foreground=globals()[fg], background=globals()[bg],
                             anchor="center", padding=(self.p(padding[0]), self.p(padding[1])), width=0, relief="flat")
        self.style.map(style, foreground=[("disabled", globals()[fg_disabled])],
                       background=[("disabled", globals()[bg]), ("active", globals()[bg])])

    def toggle(self, style, *, padding, font=BOLD, bg="CARD", idle="RAISED", chosen=("ACCENT_SOFT", "ACCENT_MARK")):
        element = "R" + style.replace(".", "_")
        if not self.painting:
            self.box(element, [("selected disabled", "RAISED", "EDGE", 1), ("disabled", idle, None, 1),
                               ("focus selected", "ACCENT_SOFT", "RING", 2),
                               ("selected", *chosen, 1.5), ("focus", idle, "RING", 2),
                               ("active", "HOVER", None, 1), ("", idle, None, 1)], 9, 72, bg)
            self.button_layout(style, element, "Radiobutton")
        self.style.configure(style, font=font, foreground=MUTED, background=globals()[bg], anchor="center",
                             padding=(self.p(padding[0]), self.p(padding[1])), width=0)
        self.style.map(style, foreground=[("disabled", DISABLED), ("selected", TEXT), ("active", TEXT)],
                       background=[("active", globals()[bg])])

    def indicator(self, name, switch, bg="CARD"):
        p, k = self.p, 4
        width, height = (p(36), p(20)) if switch else (p(18), p(18))
        gap = p(9)

        def draw(on, state):
            image = Image.new("RGBA", ((width + gap) * k, height * k), (0, 0, 0, 0))
            d = ImageDraw.Draw(image)
            off = state == "disabled"
            ring = RING if state == "focus" else None
            fill = (EDGE if off else ACCENT) if on else (RAISED if switch else INPUT)
            edge = ring or (fill if on else (BORDER if off else EDGE))
            d.rounded_rectangle((0, 0, width * k - 1, height * k - 1), height * k // 2, fill=edge)
            line = (2 if ring else 1.4) * self.s * k
            d.rounded_rectangle((line, line, width * k - 1 - line, height * k - 1 - line), height * k // 2, fill=fill)
            knob = DISABLED if off else ("#ffffff" if on else KNOB)
            if switch:
                m = 4 * self.s * k
                size = height * k - 2 * m
                x = width * k - m - size if on else m
                d.ellipse((x, m, x + size, m + size), fill=knob)
            elif on:
                m = 5.5 * self.s * k
                d.ellipse((m, m, width * k - m, height * k - m), fill=ON_ACCENT if not off else DISABLED)
            return flatten(image.resize((width + gap, height), Image.LANCZOS), globals()[bg])

        pictures = [self.keep(lambda on=on, state=state: draw(on, state)) for on, state in (
            (False, ""), (True, "disabled"), (False, "disabled"), (True, "focus"), (True, ""), (False, "focus"))]
        self.style.element_create(name, "image", pictures[0],
                                  ("disabled", "selected", pictures[1]), ("disabled", pictures[2]),
                                  ("focus", "selected", pictures[3]), ("selected", pictures[4]),
                                  ("focus", pictures[5]), sticky="w")

    def check_style(self, style, element, kind, bg):
        if not self.painting:
            self.style.layout(style, [(f"{kind}.padding", {"sticky": "nsew", "children": [
                (element, {"side": "left", "sticky": "w"}),
                (f"{kind}.label", {"side": "left", "sticky": "w"})]})])
        self.style.configure(style, font=BODY, foreground=TEXT, background=globals()[bg], padding=(0, self.p(3)))
        self.style.map(style, foreground=[("disabled", DISABLED)], background=[("active", globals()[bg])])

    def options(self):
        root = self.root
        for option, value in (("background", INPUT), ("foreground", TEXT), ("selectBackground", ACCENT),
                              ("selectForeground", ON_ACCENT), ("font", "{Segoe UI} 10"), ("relief", "flat")):
            root.option_add("*TCombobox*Listbox." + option, value)

    def build(self):
        """Na primeira vez cria os elementos; nas seguintes só reaplica as cores."""
        root, style, p = self.root, self.style, self.p
        first = not self.painting
        self.options()
        style.configure(".", background=BG, foreground=TEXT, font=BODY, focuscolor=RING,
                        troughcolor=INPUT, bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER,
                        selectbackground=ACCENT, selectforeground=ON_ACCENT, insertcolor=TEXT,
                        fieldbackground=INPUT)
        style.configure("TFrame", background=BG)
        style.configure("Card.TFrame", background=CARD)
        style.configure("TLabel", background=BG, foreground=TEXT, font=BODY)
        style.configure("Muted.TLabel", foreground=MUTED)
        style.configure("Card.TLabel", background=CARD)
        style.configure("Muted.Card.TLabel", background=CARD, foreground=MUTED)

        # Botoes: secundario (padrao), primario, discreto e abas. Variantes "Bg." ficam fora de cartões.
        for prefix, bg in (("", "CARD"), ("Bg.", "BG")):
            self.button(prefix + "TButton", "RAISED", "HOVER", "PRESSED", "PRESSED", "BORDER", bg=bg)
            self.button(prefix + "Primary.TButton", "ACCENT", "ACCENT_HOVER", "ACCENT_PRESSED", "ACCENT_OFF",
                        fg="ON_ACCENT", fg_disabled="ON_ACCENT_OFF", font=(FONT, 11, "bold"), padding=(22, 8), bg=bg)
            self.button(prefix + "Ghost.TButton", bg, "HOVER", "PRESSED", bg, "BORDER", padding=(12, 6), bg=bg)
        self.button("Tab.TButton", "BG", "RAISED", "PRESSED", "BG", bg="BG", fg="MUTED", font=(FONT, 11, "bold"),
                    padding=(8, 7))
        self.button("Selected.Tab.TButton", "SELECTED_TAB", "SELECTED_TAB", "PRESSED", "SELECTED_TAB", "ACCENT_MARK",
                    bg="BG", font=(FONT, 11, "bold"), padding=(8, 7))
        # Botões estreitos das colunas laterais e atalhos (dentro de cartões).
        self.button("Compact.TButton", "RAISED", "HOVER", "PRESSED", "PRESSED", "BORDER", padding=(8, 6))
        self.button("Chip.TButton", "CARD", "HOVER", "PRESSED", "CARD", "BORDER", padding=(4, 6))
        self.button("Selected.Chip.TButton", "ACCENT_SOFT", "ACCENT_SOFT", "PRESSED", "CARD", "ACCENT_MARK",
                    padding=(4, 6))
        self.button("Bg.Tool.TButton", "BG", "RAISED", "PRESSED", "BG", font=BODY, padding=(4, 6), bg="BG")
        self.toggle("Bg.Tile.TRadiobutton", padding=(2, 6), bg="BG", font=BODY, idle="BG", chosen=("RAISED", None))
        self.style.map("Bg.Tile.TRadiobutton", foreground=[("disabled", DISABLED), ("selected", ACCENT_MARK), ("", TEXT)])
        self.style.configure("Bg.Tile.TRadiobutton", justify="center")
        self.style.configure("Bg.Tool.TButton", justify="center")
        self.button("Bg.Niche.TButton", "RAISED", "HOVER", "PRESSED", "PRESSED", "BORDER", padding=(10, 4), bg="BG")
        self.button("Item.TButton", "CARD", "HOVER", "PRESSED", "CARD", padding=(4, 6))  # linha de uma lista aberta
        self.button("Outline.TButton", "ACCENT_SOFT", "HOVER", "PRESSED", "PRESSED", "ACCENT_MARK", padding=(8, 6))
        self.button("Bg.Outline.TButton", "ACCENT_SOFT", "HOVER", "PRESSED", "PRESSED", "ACCENT_MARK", bg="BG")

        # Página Início: botões grandes e os trabalhos guardados.
        self.button("Home.TButton", "CARD", "HOVER", "PRESSED", "CARD", "BORDER", padding=(8, 18), bg="BG")
        self.button("HomeMain.TButton", "ACCENT_SOFT", "HOVER", "PRESSED", "CARD", "ACCENT_MARK", padding=(8, 18), bg="BG")
        self.button("Saved.TButton", "CARD", "HOVER", "PRESSED", "CARD", "BORDER", font=BODY, padding=(10, 8), bg="BG")
        style.configure("Saved.TButton", anchor="w")

        self.toggle("Segment.TRadiobutton", padding=(11, 6))
        self.toggle("Bg.Segment.TRadiobutton", padding=(11, 6), bg="BG")
        self.toggle("Bg.Tight.TRadiobutton", padding=(1, 6), bg="BG")  # fileira de escolhas em janela estreita
        self.button("Bg.Tight.TButton", "RAISED", "HOVER", "PRESSED", "PRESSED", "BORDER", padding=(3, 7), bg="BG")
        self.toggle("Tile.TRadiobutton", padding=(8, 8))
        self.toggle("Reel.TRadiobutton", padding=(8, 8), font=BODY, idle="CARD", bg="BG")

        if first:
            self.indicator("Reels.switch", True)
            self.indicator("Reels.dot", False)
            self.indicator("Reels.bgswitch", True, "BG")
        self.check_style("TCheckbutton", "Reels.switch", "Checkbutton", "CARD")
        self.check_style("Bg.TCheckbutton", "Reels.bgswitch", "Checkbutton", "BG")
        self.check_style("TRadiobutton", "Reels.dot", "Radiobutton", "CARD")

        # Campos de texto.
        if first:
            self.box("Reels.field", [("disabled", "RAISED", "BORDER", 1), ("focus", "INPUT", "ACCENT_MARK", 1.5),
                                     ("hover", "INPUT", "MUTED", 1), ("", "INPUT", "EDGE", 1)], 8, 64)
            style.layout("TEntry", [("Reels.field", {"sticky": "nsew", "children": [
                ("Entry.padding", {"sticky": "nsew", "children": [("Entry.textarea", {"sticky": "nsew"})]})]})])
        style.configure("TEntry", padding=(p(10), p(7)), foreground=TEXT, background=CARD,
                        selectbackground=ACCENT, selectforeground=ON_ACCENT, insertcolor=TEXT)
        style.map("TEntry", foreground=[("disabled", MUTED)])

        if first:
            def chevron(color):
                def draw():
                    k, size = 4, p(16)
                    image = Image.new("RGBA", (size * k, size * k), INPUT)
                    d, u = ImageDraw.Draw(image), size * k / 16
                    d.line([(4 * u, 6 * u), (8 * u, 10 * u), (12 * u, 6 * u)], fill=globals()[color], width=round(1.8 * u),
                           joint="curve")
                    return flatten(image.resize((size, size), Image.LANCZOS), INPUT)
                return draw

            style.element_create("Reels.chevron", "image", self.keep(chevron("MUTED")), ("active", self.keep(chevron("TEXT"))),
                                 sticky="")
            style.layout("TCombobox", [("Reels.field", {"sticky": "nsew", "children": [
                ("Combobox.padding", {"sticky": "nsew", "children": [
                    ("Reels.chevron", {"side": "right", "sticky": ""}),
                    ("Combobox.textarea", {"sticky": "nsew"})]})]})])
        style.configure("TCombobox", fieldbackground=INPUT, background=INPUT, foreground=TEXT, arrowcolor=TEXT,
                        bordercolor=EDGE, lightcolor=INPUT, darkcolor=INPUT, arrowsize=p(14), padding=(p(8), p(5)))
        style.map("TCombobox", fieldbackground=[("readonly", INPUT), ("disabled", RAISED)],
                  foreground=[("disabled", DISABLED), ("readonly", TEXT)], background=[("active", HOVER)],
                  bordercolor=[("focus", ACCENT_MARK)], selectbackground=[("readonly", INPUT)],
                  selectforeground=[("readonly", TEXT)], arrowcolor=[("disabled", DISABLED)])

        # Rolagem, progresso e controle deslizante.
        if first:
            for orient, sticky in (("Vertical", "ns"), ("Horizontal", "ew")):
                size = (p(10), p(40)) if orient == "Vertical" else (p(40), p(10))
                thumb = self.keep(lambda size=size: flatten(rounded(*size, p(5), EDGE), CARD))
                over = self.keep(lambda size=size: flatten(rounded(*size, p(5), MUTED), CARD))
                style.element_create(f"Reels{orient}.thumb", "image", thumb, ("active", over), ("pressed", over),
                                     border=p(5), sticky="nsew")
                style.layout(f"{orient}.TScrollbar", [(f"{orient}.Scrollbar.trough", {"sticky": sticky, "children": [
                    (f"Reels{orient}.thumb", {"expand": "1", "sticky": "nsew"})]})])
            knob = self.keep(lambda: flatten(rounded(p(18), p(18), p(9), "#ffffff", ACCENT_MARK, p(4)), BG))
            knob_focus = self.keep(lambda: flatten(rounded(p(18), p(18), p(9), RING, ACCENT_MARK, p(3)), BG))
            rail = self.keep(lambda: flatten(rounded(p(40), p(6), p(3), EDGE), BG))
            style.element_create("Reels.trough", "image", rail, border=p(3), sticky="ew", width=p(40), height=p(6))
            style.element_create("Reels.slider", "image", knob, ("focus", knob_focus), ("active", knob_focus))
            style.layout("Horizontal.TScale", [("Reels.trough", {"sticky": "ew"}),
                                               ("Reels.slider", {"side": "left", "sticky": ""})])
        for orient in ("Vertical", "Horizontal"):
            style.configure(f"{orient}.TScrollbar", troughcolor=CARD, bordercolor=CARD, lightcolor=CARD,
                            darkcolor=CARD, background=CARD, relief="flat", arrowsize=p(10))
        # Barra simples, sem imagem: a animação com imagem ocupava a tela inteira do programa.
        style.configure("Horizontal.TProgressbar", background=ACCENT, troughcolor=RAISED, lightcolor=ACCENT, borderwidth=0,
                        darkcolor=ACCENT, bordercolor=BG, arrowsize=p(5))
        style.configure("Horizontal.TScale", background=BG)
        style.map("Horizontal.TScale", background=[("disabled", BG), ("active", BG)])

        # Lista de arquivos.
        if first:
            style.layout("Parts.Treeview", [("Treeview.treearea", {"sticky": "nsew"})])
            style.layout("Parts.Treeview.Item", [("Treeitem.padding", {"sticky": "nsew", "children": [
                ("Treeitem.image", {"side": "left", "sticky": ""}),
                ("Treeitem.text", {"side": "left", "sticky": ""})]})])
        style.configure("Parts.Treeview", background=INPUT, fieldbackground=INPUT, foreground=TEXT, font=BODY,
                        rowheight=p(58), borderwidth=0, indent=0)
        style.map("Parts.Treeview", background=[("selected", ACCENT_SOFT)], foreground=[("selected", TEXT)])
        style.configure("Parts.Treeview.Item", padding=(p(6), 0))
        style.configure("Parts.Treeview.Heading", background=CARD, foreground=MUTED, font=BODY,
                        relief="flat", borderwidth=0, padding=(p(6), p(3)))
        style.map("Parts.Treeview.Heading", background=[("active", CARD)])

        if first:
            # Teclado: Enter tambem aciona botoes e opcoes focados.
            for kind in ("TButton", "TRadiobutton", "TCheckbutton"):
                root.bind_class(kind, "<Return>", lambda event: event.widget.invoke())
            for kind in ("TEntry", "Text"):
                root.bind_class(kind, "<Button-3>", _edit_menu)
            root.bind_all("<MouseWheel>", _wheel)
            root.bind_all("<FocusIn>", _reveal, add="+")

    # ---------- troca de tema ----------
    def widgets(self, path="."):
        yield path
        for child in self.root.tk.splitlist(self.root.tk.call("winfo", "children", path)):
            yield from self.widgets(str(child))

    def switch(self, old: dict) -> None:
        call = self.root.tk.call
        role = {color: name for name, color in old.items()}
        self.painting = True
        for picture, draw in self.images:
            picture.paste(draw())
        self.build()
        for path in list(self.widgets()):
            for option in COLOR_OPTIONS:
                try:
                    current = str(call(path, "cget", "-" + option)).lower()
                    if current in role:
                        call(path, "configure", "-" + option, globals()[role[current]])
                except tk.TclError:
                    pass  # este widget não tem essa opção
        # Componentes com imagens próprias (cartões, miniaturas, logotipo) redesenham aqui.
        for path in list(self.widgets()):
            call("event", "generate", path, "<<ReelsTheme>>")
        for path in list(self.widgets()):
            if str(call("winfo", "toplevel", path)) == path:
                dark_title(self.root.nametowidget(path), redraw=True)
                if self.icon is not None:
                    set_icon(self.root.nametowidget(path), self.icon)


def set_icon(window, path: Path) -> None:
    try:
        window.iconbitmap(str(path))
    except tk.TclError:
        pass


def set_mode(widget, mode: str, root_folder: Path | None = None) -> None:
    """Muda o tema e repinta tudo o que está aberto. root_folder atualiza também o ícone."""
    global MODE
    if mode not in PALETTES:
        mode = DEFAULT_MODE
    theme = getattr(widget._root(), "_reels_theme", None)
    previous = theme.mode if theme else None
    MODE = mode
    globals().update(PALETTES[mode])
    theme = apply(widget)
    theme.mode = mode
    path = icon_path(root_folder)
    theme.icon = path
    if path is not None:
        try:
            theme.root.iconbitmap(default=str(path))
        except tk.TclError:
            pass
    if previous is not None and previous != mode:
        theme.switch(dict(PALETTES[previous]))


def set_accent(widget, name: str) -> None:
    """Troca a cor dos botões e marcas, na hora, em tudo o que está aberto."""
    before = dict(PALETTES[MODE])
    _dye(name)
    globals().update(PALETTES[MODE])
    apply(widget).switch(before)


def apply(widget) -> _Theme:
    """Aplica o tema uma vez por interpretador Tk; pode ser chamado por qualquer janela."""
    root = widget._root()
    theme = getattr(root, "_reels_theme", None)
    if theme is None:
        theme = root._reels_theme = _Theme(root)

        def release(event) -> None:
            # Solta as imagens aqui, na thread da tela: deixadas para o coletor de lixo, podiam ser
            # apagadas por uma thread de trabalho, que ficava parada esperando o Tk.
            if event.widget is root:
                theme.images.clear()
                theme.icons.clear()

        root.bind("<Destroy>", release, add="+")
    return theme


def dark_title(window, redraw=False) -> None:
    if sys.platform != "win32":
        return
    try:
        window.update_idletasks()
        user, dwm = ctypes.windll.user32, ctypes.windll.dwmapi
        user.GetParent.argtypes, user.GetParent.restype = [ctypes.c_void_p], ctypes.c_void_p
        dwm.DwmSetWindowAttribute.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
        handle = user.GetParent(window.winfo_id())
        value = ctypes.c_int(MODE == "escuro")
        for attribute in (20, 19):
            if not dwm.DwmSetWindowAttribute(handle, attribute, ctypes.byref(value), ctypes.sizeof(value)):
                break
        if redraw:  # o Windows 10 só repinta a barra quando a janela "muda de foco"
            user.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
            active = user.GetForegroundWindow() == handle
            user.SendMessageW(handle, 0x0086, int(not active), 0)
            user.SendMessageW(handle, 0x0086, int(active), 0)
    except (AttributeError, OSError, tk.TclError):
        pass


def window(panel, title: str | None = None) -> None:
    theme = apply(panel)
    panel.configure(background=BG)
    if title:
        panel.title(title)
    if theme.icon is not None and isinstance(panel, tk.Toplevel):
        set_icon(panel, theme.icon)
    if isinstance(panel, (tk.Tk, tk.Toplevel)):
        dark_title(panel)


def fit(panel, width: int = 0, height: int = 0, *, parent=None) -> None:
    """Dimensiona a janela pelo conteudo (ou pelo tamanho logico pedido) sem passar da tela."""
    panel.update_idletasks()
    screen_w, screen_h = panel.winfo_screenwidth(), panel.winfo_screenheight()
    w = min(max(px(panel, width), panel.winfo_reqwidth()), screen_w - px(panel, 16))
    h = min(max(px(panel, height), panel.winfo_reqheight()), screen_h - px(panel, 40) - 40)
    x, y = (screen_w - w) // 2, max(0, (screen_h - h - 70) // 2)
    if parent is not None and parent.winfo_viewable():
        top = parent.winfo_toplevel()
        x = max(0, min(screen_w - w, top.winfo_rootx() + (top.winfo_width() - w) // 2))
        y = max(0, min(screen_h - h - 70, top.winfo_rooty() + (top.winfo_height() - h) // 2 - 20))
    panel.geometry(f"{w}x{h}+{x}+{y}")


def _edit_menu(event) -> str:
    """Botão direito nos campos de texto: colar, copiar, recortar e selecionar tudo."""
    field = event.widget
    editable = str(field.cget("state")) == "normal"
    field.focus_set()
    try:
        chosen = bool(field.selection_present() if isinstance(field, ttk.Entry) else field.tag_ranges("sel"))
    except tk.TclError:
        chosen = False
    menu = tk.Menu(field, tearoff=False, font=BODY, background=CARD, foreground=TEXT, borderwidth=0,
                   activebackground=ACCENT, activeforeground=ON_ACCENT, disabledforeground=DISABLED)
    for title, action, allowed in (("Colar", "<<Paste>>", editable), ("Copiar", "<<Copy>>", chosen),
                                   ("Recortar", "<<Cut>>", chosen and editable), ("Selecionar tudo", "<<SelectAll>>", True)):
        menu.add_command(label=title, command=lambda action=action: field.event_generate(action),
                         state="normal" if allowed else "disabled")
    previous = getattr(field, "_edit_menu", None)
    if previous is not None:
        previous.destroy()
    field._edit_menu = menu
    try:
        menu.tk_popup(event.x_root, event.y_root)
    finally:
        menu.grab_release()
    return "break"


def seek_bar(slider) -> None:
    """Clicar ou arrastar em qualquer ponto da barra leva direto para lá."""
    def move(event) -> str:
        if not slider.instate(("disabled",)):
            slider.set(slider.get(event.x, event.y))
        return "break"

    slider.bind("<ButtonPress-1>", move, add="+")
    slider.bind("<B1-Motion>", move)
    slider.bind("<ButtonRelease-1>", lambda _event: "break", add="+")


def autowrap(label, margin: int = 2):
    label.bind("<Configure>", lambda event: label.configure(wraplength=max(80, event.width - margin)), add="+")
    return label


def text_widget(widget) -> None:
    widget.configure(background=INPUT, foreground=TEXT, insertbackground=TEXT, relief="flat", borderwidth=0,
                     highlightthickness=1, highlightbackground=BORDER, highlightcolor=ACCENT,
                     selectbackground=ACCENT, selectforeground=ON_ACCENT, font=BODY)


def text_widget_list(widget) -> None:
    widget.configure(background=INPUT, foreground=TEXT, relief="flat", borderwidth=0, font=BODY,
                     highlightthickness=1, highlightbackground=BORDER, highlightcolor=ACCENT,
                     selectbackground=ACCENT, selectforeground=ON_ACCENT)


def autoscroll(bar, view):
    """Para usar como yscrollcommand: a barra só aparece quando há o que rolar."""
    state = {"options": None}

    def update(first, last):
        needed = float(first) > 0 or float(last) < 1
        manager = bar.winfo_manager()
        if not needed and manager == "pack":
            state["options"] = {key: value for key, value in bar.pack_info().items() if key != "in"}
            bar.pack_forget()
        elif not needed and manager == "grid":
            state["options"] = "grid"
            bar.grid_remove()
        elif needed and not manager and state["options"] == "grid":
            bar.grid()
        elif needed and not manager and state["options"]:
            bar.pack(**state["options"], before=view)
        bar.set(first, last)

    return update


class Card(tk.Frame):
    """Cartao com cantos arredondados. O conteudo vai em .body."""

    def __init__(self, parent, *, padx=16, pady=14, radius=14):
        apply(parent)
        backdrop = str(parent.cget("bg")) if "bg" in parent.keys() else BG
        super().__init__(parent, background=backdrop)
        self.radius = px(parent, radius)
        self.size = None
        self.back = tk.Label(self, borderwidth=0, background=backdrop)
        self.back.place(x=0, y=0, relwidth=1, relheight=1)
        self.body = tk.Frame(self, background=CARD)
        self.body.pack(fill="both", expand=True, padx=px(parent, padx), pady=px(parent, pady))
        self.bind("<Configure>", lambda event: self._paint((event.width, event.height)))
        self.bind("<<ReelsTheme>>", lambda _event: self._repaint())

    def _repaint(self):
        self.size = None
        self._paint((self.winfo_width(), self.winfo_height()))

    def _paint(self, size):
        if size == self.size or min(size) < 2 * self.radius + 2:
            return
        self.size = size
        self.picture = photo(self, rounded(*size, self.radius, CARD, BORDER, 1))
        self.back.configure(image=self.picture)


class ScrollPage(tk.Frame):
    """Area que ocupa o espaco disponivel e ganha rolagem so quando o conteudo nao cabe."""

    def __init__(self, parent, *, background=None):
        apply(parent)
        background = background or BG
        super().__init__(parent, background=background)
        self.canvas = tk.Canvas(self, background=background, highlightthickness=0, borderwidth=0,
                                width=1, height=1)
        self.bar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.inner = tk.Frame(self.canvas, background=background)
        self.item = self.canvas.create_window(0, 0, anchor="nw", window=self.inner)
        self.canvas.configure(yscrollcommand=self.bar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.state = None
        self.canvas.bind("<Configure>", lambda _event: self.refresh())
        self.timer = self.after(60, self._watch)
        self.bind("<Destroy>", self._stop, add="+")

    def refresh(self):
        width, height = self.canvas.winfo_width(), self.canvas.winfo_height()
        needed = self.inner.winfo_reqheight()
        if (width, height, needed) == self.state:
            return
        self.state = (width, height, needed)
        self.canvas.itemconfigure(self.item, width=width, height=max(height, needed))
        self.canvas.configure(scrollregion=(0, 0, width, max(height, needed)))
        if needed > height > 1:
            if not self.bar.winfo_manager():
                self.bar.pack(side="right", fill="y", before=self.canvas)
                self.canvas.yview_moveto(0)
        elif self.bar.winfo_manager():
            self.bar.pack_forget()
            self.canvas.yview_moveto(0)

    def request(self):
        """Faz a area pedir o tamanho do conteudo (usado ao dimensionar dialogos)."""
        self.update_idletasks()
        self.canvas.configure(width=self.inner.winfo_reqwidth(), height=self.inner.winfo_reqheight())

    def _watch(self):
        self.refresh()
        self.timer = self.after(150, self._watch)

    def _stop(self, event):
        if event.widget is self and self.timer is not None:
            self.after_cancel(self.timer)
            self.timer = None


def _scroll_parent(widget):
    while widget is not None and not isinstance(widget, str):
        if isinstance(widget, ScrollPage):
            return widget
        widget = widget.master
    return None


def _wheel(event):
    widget = event.widget
    if isinstance(widget, str) or isinstance(widget, (tk.Listbox, ttk.Treeview, ttk.Combobox)):
        return
    if isinstance(widget, tk.Text) and widget.yview() != (0.0, 1.0):
        return
    page = _scroll_parent(widget)
    if page is not None and page.bar.winfo_manager():
        page.canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")


def _reveal(event):
    widget = event.widget
    page = _scroll_parent(widget) if not isinstance(widget, str) else None
    if page is None or widget is page or not page.bar.winfo_manager():
        return
    top = widget.winfo_rooty() - page.inner.winfo_rooty()
    total = max(1, page.inner.winfo_height())
    first, last = page.canvas.yview()
    if top < first * total or top + widget.winfo_height() > last * total:
        page.canvas.yview_moveto(max(0, top - 20) / total)


def tooltip(widget, text) -> None:
    """Dica curta que aparece quando o mouse para sobre o controle."""
    state = {"after": None, "tip": None}

    def hide(_event=None):
        if state["after"] is not None:
            widget.after_cancel(state["after"])
            state["after"] = None
        if state["tip"] is not None:
            state["tip"].destroy()
            state["tip"] = None

    def show():
        state["after"] = None
        value = text() if callable(text) else text
        if not value:
            return
        tip = state["tip"] = tk.Toplevel(widget)
        tip.overrideredirect(True)
        tip.configure(background=EDGE)
        tk.Label(tip, text=value, background=RAISED, foreground=TEXT, font=BODY, justify="left",
                 wraplength=px(widget, 280), padx=px(widget, 8), pady=px(widget, 6)).pack(padx=1, pady=1)
        tip.update_idletasks()
        x = min(widget.winfo_rootx(), widget.winfo_screenwidth() - tip.winfo_reqwidth() - 8)
        y = widget.winfo_rooty() + widget.winfo_height() + px(widget, 6)
        if y + tip.winfo_reqheight() > widget.winfo_screenheight() - 48:
            y = widget.winfo_rooty() - tip.winfo_reqheight() - px(widget, 6)
        tip.geometry(f"+{x}+{y}")

    def plan(_event=None):
        hide()
        state["after"] = widget.after(550, show)

    widget.bind("<Enter>", plan, add="+")
    widget.bind("<Leave>", hide, add="+")
    widget.bind("<ButtonPress>", hide, add="+")
    widget.bind("<Destroy>", hide, add="+")


def work_area(widget) -> tuple[int, int, int, int]:
    """Área útil da tela (sem a barra de tarefas): x, y, largura, altura."""
    if sys.platform == "win32":
        class Rect(ctypes.Structure):
            _fields_ = [(name, ctypes.c_long) for name in ("left", "top", "right", "bottom")]

        area = Rect()
        if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(area), 0):
            return area.left, area.top, area.right - area.left, area.bottom - area.top
    return 0, 0, widget.winfo_screenwidth(), widget.winfo_screenheight() - 48
