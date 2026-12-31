"""Modelos prontos de arte: a foto da pessoa dentro de um desenho feito (pôster, revista, polaroid, oferta…). Sem janela.

Cada modelo é uma função que desenha num ``Board``. Medidas em frações do quadro, para servir em qualquer formato.
"""
from __future__ import annotations

import colorsys
from dataclasses import dataclass, field
from functools import lru_cache
import math
from pathlib import Path
import random

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

import reels_fonts

LETTERS = Path(__file__).resolve().parent / "letras"
SHAPES = {"4:5": 4 / 5, "1:1": 1.0, "9:16": 9 / 16}
EDGE = 2160


@dataclass(frozen=True)
class Design:
    name: str
    kind: str
    fields: tuple  # ((nome do campo, texto de exemplo), …)
    colors: tuple  # paletas (fundo, letra, destaque)
    draw: object = field(repr=False, compare=False)
    photos: int = 1
    cut: bool = False  # precisa da pessoa separada do fundo
    drawn: int = -1  # quantos dos textos ``draw`` escreve; os outros foram postos pela pessoa (-1: todos)
    tweaks: dict = field(default_factory=dict, repr=False, compare=False)  # mexidas guardadas junto com o modelo
    free: bool = False  # começado do zero: qualquer número de fotos, cada uma onde a pessoa quiser
    art: bool | None = None  # copiado: começa com o desenho original (True) ou só com a foto da pessoa (False); None = não tem desenho guardado


class Piece(str):
    """Texto que sabe de que campo veio, para a pessoa poder clicar nele e mexer."""
    index = -1

    def __new__(cls, text: str, index: int):
        made = super().__new__(cls, text)
        made.index = index
        return made


@lru_cache(maxsize=64)
def letter(name: str, size: int):
    path = LETTERS / f"{name}.ttf"
    if not path.is_file():
        path = reels_fonts.find(name) or LETTERS / "Montserrat-800.ttf"
    return ImageFont.truetype(str(path), max(6, size))


def rgb(color) -> tuple[int, int, int]:
    return tuple(int(color[i:i + 2], 16) for i in (1, 3, 5)) if isinstance(color, str) else tuple(color[:3])


def blend(one, two, part: float) -> tuple[int, int, int]:
    return tuple(round(a + (b - a) * part) for a, b in zip(rgb(one), rgb(two)))


def light(color) -> float:
    red, green, blue = rgb(color)
    return (.2126 * red + .7152 * green + .0722 * blue) / 255


def palettes_of(photo: Image.Image) -> list[tuple[str, str, str]]:
    """Duas paletas tiradas da foto: uma clara e uma escura."""
    small = photo.convert("RGB").resize((80, 80)).quantize(12, method=Image.Quantize.MEDIANCUT)
    colors, used = small.getpalette()[:36], small.histogram()[:12]
    best, score = (200, 90, 60), -1.0
    for index, count in enumerate(used):
        color = colors[index * 3:index * 3 + 3]
        if len(color) == 3:
            _hue, bright, strong = colorsys.rgb_to_hls(*(value / 255 for value in color))
            now = strong * (1 - abs(bright - .5) * 1.4) * (count + 120) ** .4
            if now > score:
                best, score = color, now
    hue, _bright, strong = colorsys.rgb_to_hls(*(value / 255 for value in best))
    made = lambda bright, power: "#%02x%02x%02x" % tuple(round(value * 255) for value in colorsys.hls_to_rgb(hue, bright, min(1, strong * power)))
    return [(made(.88, .7), made(.16, .8), made(.45, 1.1)), (made(.13, .8), made(.93, .6), made(.6, 1.2))]


class Board:
    def __init__(self, size, photos, cuts, texts, colors, slots, tweaks=None):
        self.size, self.photos, self.cuts, self.slots = size, photos, cuts, slots
        self.texts = [Piece(text, index) for index, text in enumerate(texts)]
        self.tweaks = tweaks or {}  # "t0" (texto), "f0" (foto): {"x", "y", "size", "turn", "color", "font", "form", "off"}
        self.w, self.h = size
        self.unit = min(size) / 100  # 1% do lado menor
        self.back, self.ink, self.pop = colors
        self.image = Image.new("RGB", size, rgb(self.back))
        self.spots: list = []  # (número da foto, caixa) para arrastar a foto certa
        self.words: dict[int, list] = {}  # número do texto -> onde ele caiu (alguns saem em dois pedaços)
        self.parts: list = []  # (nome da peça, caixa) na ordem em que foram postas: "e0" enfeite, "f0" foto com moldura
        self.count, self.inside = 0, False
        self.last = None
        self.late: list = []  # o que a pessoa mandou pôr na frente de tudo
        self.random = random.Random(7)

    # -- o que a pessoa mexeu
    def tweak(self, text) -> dict:
        return self.tweaks.get(f"t{text.index}", {}) if isinstance(text, Piece) else {}

    def moved(self, box, tweak: dict) -> tuple[int, int, int, int]:
        """A caixa no lugar e no tamanho que a pessoa deixou."""
        if not tweak:
            return tuple(box)
        size, x, y = tweak.get("size", 1), (box[0] + box[2]) / 2 + tweak.get("x", 0) * self.w, (box[1] + box[3]) / 2 + tweak.get("y", 0) * self.h
        wide, tall = (box[2] - box[0]) * size / 2, (box[3] - box[1]) * size / 2
        return round(x - wide), round(y - tall), round(x + wide), round(y + tall)

    def part(self, draw, key: str | None = None) -> None:
        """Desenha uma peça inteira (enfeite, moldura com foto) que a pessoa pode mover, aumentar, girar, pintar ou apagar."""
        if self.inside:  # já faz parte de outra peça
            draw()
            return
        if key is None:
            key, self.count = f"e{self.count}", self.count + 1
        tweak = self.tweaks.get(key, {})
        if tweak.get("off"):
            return
        if tweak.get("front") and self.late is not None:
            self.late.append(lambda: self.part(draw, key))
            return
        change = {name: value for name, value in tweak.items() if name != "front" and value not in (0, None)}
        if not change and max(self.size) > 1500:  # tamanho final e sem mexida: direto na arte
            self.inside = True
            draw()
            self.inside = False
            return
        base, start = self.image, len(self.spots)
        # Desenhada no preto e no branco, a diferença é a transparência exata, seja qual for o jeito de pintar.
        self.inside, sides = True, []
        for back in ((0, 0, 0), (255, 255, 255)):
            del self.spots[start:]
            self.image = Image.new("RGB", self.size, back)
            draw()
            sides.append(self.image)
        self.image, self.inside = base, False
        layer = sides[0].copy()
        layer.putalpha(ImageChops.invert(ImageChops.subtract(sides[1], sides[0]).getchannel("G")))
        box = layer.getchannel("A").point(lambda value: 255 if value > 24 else 0).getbbox()
        whole = layer.getchannel("A").getbbox()
        if not box:
            return
        size, x, y = tweak.get("size", 1), tweak.get("x", 0) * self.w, tweak.get("y", 0) * self.h
        middle = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        at = lambda left, top, right, down: (round(middle[0] + (left - middle[0]) * size + x), round(middle[1] + (top - middle[1]) * size + y),
                                             round(middle[0] + (right - middle[0]) * size + x), round(middle[1] + (down - middle[1]) * size + y))
        layer = layer.crop(whole)
        if tweak.get("color"):
            layer = painted(layer, rgb(tweak["color"]))
        spot = at(*whole)
        if size != 1:
            layer = layer.resize((max(1, spot[2] - spot[0]), max(1, spot[3] - spot[1])), Image.Resampling.LANCZOS)
        left, top = spot[:2]
        if tweak.get("turn"):
            center = left + layer.width / 2, top + layer.height / 2
            layer = layer.rotate(tweak["turn"], Image.Resampling.BICUBIC, expand=True)
            left, top = round(center[0] - layer.width / 2), round(center[1] - layer.height / 2)
        seen = max(0, left), max(0, top), min(self.w, left + layer.width), min(self.h, top + layer.height)
        if seen[2] > seen[0] and seen[3] > seen[1]:
            layer = layer.crop((seen[0] - left, seen[1] - top, seen[2] - left, seen[3] - top))
            rest = ImageChops.invert(layer.getchannel("A"))
            under = ImageChops.multiply(self.image.crop(seen).convert("RGB"), Image.merge("RGB", (rest,) * 3))
            self.image.paste(ImageChops.add(under, Image.merge("RGB", layer.split()[:3])), seen[:2])
        self.parts.append((key, at(*box)))
        self.spots[start:] = [(index, at(*spot)) for index, spot in self.spots[start:]]

    def tag(self, text, box, color, radius: float = 0) -> None:
        """Fundo colorido de um texto (botão, etiqueta): anda, cresce e some com ele."""
        if text.strip() and self.tweak(text).get("front") and self.late is not None:
            self.late.append(lambda: self.tag(text, box, color, radius))
        elif text.strip():
            self.rect(self.moved(box, self.tweak(text)), color, radius)
            if isinstance(text, Piece):  # clicar no botão é clicar no texto dele
                self.parts.append((f"t{text.index}", self.moved(box, self.tweak(text))))

    # -- caixas
    def box(self, left, top, right, down) -> tuple[int, int, int, int]:
        return round(left * self.w), round(top * self.h), round(right * self.w), round(down * self.h)

    def paste(self, layer: Image.Image, left: float, top: float) -> None:
        mask = layer.getchannel("A") if layer.mode == "RGBA" else None
        self.image.paste(layer.convert("RGB"), (round(left), round(top)), mask)

    def over(self, layer: Image.Image, angle: float, x: float, y: float, shadow: float = 0) -> None:
        """Cola uma peça girada com o centro em (x, y) pixels e sombra macia."""
        room = round(self.unit * 3 * bool(shadow))
        if angle:
            layer = layer.rotate(angle, Image.Resampling.BICUBIC, expand=True)
        if shadow:
            dark = Image.new("L", (layer.width + 2 * room, layer.height + 2 * room), 0)
            dark.paste(layer.getchannel("A").point(lambda value: round(value * shadow)), (room, room))
            dark = dark.filter(ImageFilter.GaussianBlur(self.unit * 1.1))
            self.image.paste((0, 0, 0), (round(x - layer.width / 2 - room), round(y - layer.height / 2 - room + self.unit * .7)), dark)
        self.paste(layer, x - layer.width / 2, y - layer.height / 2)

    def shape(self, draw, color, alpha: float = 1.0, soft: float = 0) -> None:
        """``draw(ImageDraw em 2x, 2)`` pinta uma máscara; sai lisa."""
        mask = Image.new("L", (self.w * 2, self.h * 2), 0)
        draw(ImageDraw.Draw(mask), 2)
        mask = mask.resize(self.size, Image.Resampling.BOX)
        if soft:
            mask = mask.filter(ImageFilter.GaussianBlur(soft * self.unit))
        if alpha < 1:
            mask = mask.point(lambda value: round(value * alpha))
        self.image.paste(rgb(color), (0, 0), mask)

    def rect(self, box, color, radius: float = 0, alpha: float = 1.0) -> None:
        self.shape(lambda draw, by: draw.rounded_rectangle([value * by for value in box], radius * self.unit * by, fill=255), color, alpha)

    def fade(self, top: float, down: float, color, power: float = .85) -> None:
        """Escurece aos poucos de ``top`` até ``down`` (frações da altura; pode ser de baixo para cima)."""
        rows = np.linspace(0, 1, self.h)
        level = np.clip((rows - top) / (down - top), 0, 1) ** 1.3 * power * 255
        self.image.paste(rgb(color), (0, 0), Image.fromarray(np.repeat(level.astype(np.uint8)[:, None], self.w, 1)))

    def grain(self, power: float = .05) -> None:
        noise = np.random.default_rng(3).normal(0, 255 * power, (min(self.h, 1100), min(self.w, 1100)))
        noise = np.asarray(Image.fromarray(noise.astype(np.float32)).resize(self.size, Image.Resampling.BILINEAR))
        self.image = Image.fromarray(np.clip(np.asarray(self.image, dtype=np.float32) + noise[..., None], 0, 255).astype(np.uint8))

    # -- fotos
    def picture(self, room, index: int = 0, look: str = "", focus: float = .42) -> Image.Image:
        """A foto cobrindo ``room``, no ponto e no zoom que a pessoa deixou."""
        photo = self.photos[min(index, len(self.photos) - 1)]
        zoom, x, y = self.slots.get(index, (1.0, None, None))
        if x is None:
            x, y = self.middle(index, focus)
        scale = max(room[0] / photo.width, room[1] / photo.height) * zoom
        wide, tall = min(room[0] / scale, photo.width), min(room[1] / scale, photo.height)
        left = min(max(x * photo.width - wide / 2, 0), photo.width - wide)
        top = min(max(y * photo.height - tall / 2, 0), photo.height - tall)
        made = photo.resize((max(1, round(room[0])), max(1, round(room[1]))), Image.Resampling.LANCZOS, (left, top, left + wide, top + tall), reducing_gap=2)
        if look == "cinza":
            made = ImageOps.autocontrast(made.convert("L"), cutoff=1).convert("RGB")
        elif look == "escura":
            made = ImageEnhance.Brightness(made).enhance(.55)
        elif look == "filme":
            made = Image.blend(ImageEnhance.Color(made).enhance(.8), Image.new("RGB", made.size, (238, 205, 160)), .13)
        return made

    def middle(self, index: int, focus: float) -> tuple[float, float]:
        """Sem a pessoa mexer, o meio da foto é o rosto (parte de cima do recorte) quando ele é conhecido."""
        cut = self.cuts[index] if index < len(self.cuts) else None
        found = cut.getchannel("A").getbbox() if cut is not None else None
        if not found:
            return .5, focus
        return (found[0] + found[2]) / 2 / cut.width, (found[1] + (found[3] - found[1]) * .35) / cut.height

    def cover(self, index: int = 0, look: str = "") -> None:
        self.image.paste(self.picture(self.size, index, look), (0, 0))
        self.spots.append((index, (0, 0, *self.size)))

    def photo(self, box, index: int = 0, *, radius: float = 0, look: str = "", mask: Image.Image | None = None, fixed: bool = False) -> None:
        """``fixed``: a foto é o fundo da arte; não anda, só o que aparece dentro dela."""
        if not self.inside and not fixed:
            self.part(lambda: self.photo(box, index, radius=radius, look=look, mask=mask), f"f{index}")
            return
        room = box[2] - box[0], box[3] - box[1]
        if mask is None:
            mask = Image.new("L", (room[0] * 2, room[1] * 2), 0)
            ImageDraw.Draw(mask).rounded_rectangle((0, 0, room[0] * 2 - 1, room[1] * 2 - 1), radius * self.unit * 2, fill=255)
        self.image.paste(self.picture(room, index, look), box[:2], mask.resize(room, Image.Resampling.BOX))
        self.spots.append((index, box))

    def card(self, x: float, y: float, wide: float, angle: float, index: int, *, tall: float = 1.0, look: str = "filme", edge: float = .055,
             foot: float = .2, paper="#fbfaf6", shadow: float = .5, text: str = "", font: str = "Caveat-700") -> None:
        """Foto de papel (polaroid). x, y: centro em frações; wide: largura em pixels."""
        if not self.inside:
            self.part(lambda: self.card(x, y, wide, angle, index, tall=tall, look=look, edge=edge, foot=foot, paper=paper, shadow=shadow, text=text, font=font), f"f{index}")
            return
        wide, side = round(wide), round(wide * edge)
        room = wide - 2 * side, round((wide - 2 * side) * tall)
        layer = Image.new("RGBA", (wide, room[1] + side + round(wide * foot)), (*rgb(paper), 255))
        layer.paste(self.picture(room, index, look), (side, side))
        if text and foot > .1:
            size = round(wide * foot * .62)
            while size > 8 and letter(font, size).getlength(text) > room[0]:
                size -= 1
            ImageDraw.Draw(layer).text((wide / 2, side + room[1] + wide * foot * .48), text, font=letter(font, size), fill=(45, 42, 40), anchor="mm")
        self.over(layer, angle, x * self.w, y * self.h, shadow)
        self.spots.append((index, (round(x * self.w - layer.width / 2), round(y * self.h - layer.height / 2),
                                   round(x * self.w + layer.width / 2), round(y * self.h + layer.height / 2))))

    def person(self, box, *, look: str = "", outline: float = 0, color="#ffffff", shadow: float = 0, glow=None, down: bool = True) -> None:
        """A pessoa recortada cabendo em ``box``, encostada embaixo."""
        cut = self.cuts[0]
        found = cut.getchannel("A").point(lambda value: 255 if value > 40 else 0).getbbox() or (0, 0, *cut.size)
        zoom, x, y = self.slots.get(0, (1.0, None, None))
        piece = cut.crop(found)
        room = box[2] - box[0], box[3] - box[1]
        scale = min(room[0] / piece.width, room[1] / piece.height) * zoom
        if down and found[3] >= cut.height * .97 and piece.width * room[1] / piece.height < room[0] * 1.35:
            scale = max(scale, room[1] / piece.height * zoom)  # cortada embaixo na foto: tem de chegar até a borda
        piece = piece.resize((max(1, round(piece.width * scale)), max(1, round(piece.height * scale))), Image.Resampling.LANCZOS, reducing_gap=2)
        if look == "cinza":
            alpha = piece.getchannel("A")
            piece = ImageOps.autocontrast(piece.convert("RGB").convert("L"), cutoff=1).convert("RGB")
            piece.putalpha(alpha)
        left = (box[0] + box[2] - piece.width) / 2 - ((x if x is not None else .5) - .5) * self.w
        top = box[3] - piece.height - ((y if y is not None else .5) - .5) * self.h
        alpha, wide = piece.getchannel("A"), round(max(outline, 0) * self.unit)
        if wide or glow or shadow:
            room = wide + round(self.unit * 6)
            whole = Image.new("L", (piece.width + 2 * room, piece.height + 2 * room), 0)
            whole.paste(alpha, (room, room))
            if found[3] >= cut.height * .97 and top + piece.height >= self.h - 2:  # sem contorno na borda de baixo
                whole.paste(alpha.crop((0, piece.height - 2, piece.width, piece.height - 1)).resize((piece.width, room)), (room, room + piece.height))
            grown = grow(whole, wide) if wide else whole
            at = round(left - room), round(top - room)
            if shadow:
                self.image.paste((0, 0, 0), (at[0] + round(self.unit), at[1] + round(self.unit * 1.4)),
                                 grown.filter(ImageFilter.GaussianBlur(self.unit * 1.5)).point(lambda value: round(value * shadow)))
            if glow:
                for blur, power in ((5, .8), (2, .95)):
                    self.image.paste(rgb(glow), at, grown.filter(ImageFilter.GaussianBlur(self.unit * blur)).point(lambda value: min(255, round(value * power * 1.5))))
            if wide:
                self.image.paste(rgb(color), at, grown)
        self.paste(piece, left, top)
        self.spots.append((0, (round(left), round(top), round(left + piece.width), round(top + piece.height))))

    def behind(self, index: int = 0) -> None:
        """Repõe a pessoa por cima do que já foi escrito, no mesmo lugar em que está em ``cover``."""
        keep, self.photos = self.photos, [self.cuts[index].convert("RGBA")]
        self.image.paste(piece := self.picture(self.size, 0), (0, 0), piece)
        self.photos = keep

    # -- texto
    def write(self, text: str, box, font: str, color, *, align: str = "m", angle: float = 0, lines: int = 1, tight: float = 1.04, stroke: float = 0,
              edge="#000000", shadow: float = 0, spread: float = 0, high: str = "m", most: float = 0, glow=None) -> tuple:
        """Escreve no maior tamanho que cabe na caixa. ``angle`` 90 escreve de pé. Devolve onde caiu (esquerda, topo, direita, baixo)."""
        if self.tweak(text).get("front") and self.late is not None and text.strip():
            self.late.append(lambda: self.write(text, box, font, color, align=align, angle=angle, lines=lines, tight=tight, stroke=stroke, edge=edge,
                                                shadow=shadow, spread=spread, high=high, most=most, glow=glow))
            self.last = None
            return tuple(box)
        index, tweak = text.index if isinstance(text, Piece) else -1, self.tweak(text)
        lines = max(lines, text.strip().count("\n") + 1)  # quem apertou Enter quer outra linha
        text = text.strip() if lines > 1 else " ".join(text.split())
        if not text:
            return box[0], box[1], box[0], box[1]
        box, most = self.moved(box, tweak), most * tweak.get("size", 1)
        font, color, turn = tweak.get("font") or font, tweak.get("color") or color, tweak.get("turn", 0)
        wide, tall = box[2] - box[0], box[3] - box[1]
        if angle in (90, 270):
            wide, tall = tall, wide
        size, rows = self.fit(text, wide, tall, font, lines, tight, spread, most)
        face, gap = letter(font, size), spread * size
        step, border = size * tight, round(stroke * size)
        heads = [face.getbbox(row, anchor="ls") for row in rows]
        up, low = -min(head[1] for head in heads[:1]), max(head[3] for head in heads[-1:])
        height = up + step * (len(rows) - 1) + low
        pad = border + round(size * .25)
        lengths = [face.getlength(row) + gap * (len(row) - 1) for row in rows]
        layer = Image.new("L", (round(max(lengths)) + 2 * pad, round(height) + 2 * pad), 0)
        fat = Image.new("L", layer.size, 0) if border else None
        for number, (row, length) in enumerate(zip(rows, lengths)):
            x = pad + {"l": 0, "m": (max(lengths) - length) / 2, "r": max(lengths) - length}[align]
            y = pad + up + number * step
            for piece in (row if gap else [row]):
                for mask, extra in ((layer, 0), (fat, border)):
                    if mask is not None:
                        ImageDraw.Draw(mask).text((x, y), piece, font=face, fill=255, anchor="ls", stroke_width=extra)
                x += face.getlength(piece) + gap
        if angle:
            layer = layer.rotate(angle, Image.Resampling.BICUBIC, expand=True)
            fat = fat.rotate(angle, Image.Resampling.BICUBIC, expand=True) if fat else None
        middle = angle not in (0, 90, 270)
        side = "m" if angle else align
        x = {"l": box[0] - pad, "m": (box[0] + box[2] - layer.width) / 2, "r": box[2] - layer.width + pad}[side]
        y = (box[1] + box[3] - layer.height) / 2 if middle or angle or high == "m" else box[1] - pad if high == "t" else box[3] - layer.height + pad
        if turn:
            middle_x, middle_y = x + layer.width / 2, y + layer.height / 2
            layer = layer.rotate(turn, Image.Resampling.BICUBIC, expand=True)
            fat = fat.rotate(turn, Image.Resampling.BICUBIC, expand=True) if fat else None
            x, y = middle_x - layer.width / 2, middle_y - layer.height / 2
        at = round(x), round(y)
        if index >= 0:
            self.words.setdefault(index, []).append((at[0] + pad, at[1] + pad, at[0] + layer.width - pad, at[1] + layer.height - pad))
            self.last = layer, at
        if shadow:
            self.image.paste((0, 0, 0), (at[0], at[1] + round(size * .04)), (fat or layer).filter(ImageFilter.GaussianBlur(max(1, size * .06))).point(
                lambda value: round(value * shadow)))
        if glow:
            wide_layer = ImageOps.expand(layer, round(size * .7))
            for blur, power in ((.3, 1.5), (.1, 1.2)):
                self.image.paste(rgb(glow), (at[0] - round(size * .7), at[1] - round(size * .7)),
                                 wide_layer.filter(ImageFilter.GaussianBlur(size * blur)).point(lambda value: min(255, round(value * power))))
        if fat:
            self.image.paste(rgb(edge), at, fat)
        self.image.paste(rgb(color), at, layer)
        return at[0] + pad, at[1] + pad, at[0] + layer.width - pad, at[1] + layer.height - pad

    def fit(self, text: str, wide: float, tall: float, font: str, lines: int, tight: float, spread: float, most: float):
        low, high, best = 6, round(min(tall * 1.5, most * self.unit if most else 1e9)), None
        while low <= high:
            size = (low + high) // 2
            rows = self.wrap(text, letter(font, size), wide, spread * size)
            face = letter(font, size)
            up, down = -face.getbbox(rows[0], anchor="ls")[1], face.getbbox(rows[-1], anchor="ls")[3]
            if len(rows) <= lines and up + size * tight * (len(rows) - 1) + down <= tall and max(
                    face.getlength(row) + spread * size * (len(row) - 1) for row in rows) <= wide:
                best, low = (size, rows), size + 1
            else:
                high = size - 1
        return best or (6, self.wrap(text, letter(font, 6), wide, 0)[:lines])

    @staticmethod
    def wrap(text: str, face, wide: float, gap: float) -> list[str]:
        rows = []
        for part in text.splitlines() or [""]:
            row = ""
            for word in part.split():
                longer = f"{row} {word}".strip()
                if not row or face.getlength(longer) + gap * (len(longer) - 1) <= wide:
                    row = longer
                else:
                    rows.append(row)
                    row = word
            rows.append(row)
        return [row for row in rows if row] or [" "]

    # -- enfeites
    def tape(self, x: float, y: float, wide: float, angle: float, color="#e8d9a8") -> None:
        size = round(wide), round(wide * .27)
        layer, teeth = Image.new("RGBA", size, (0, 0, 0, 0)), 7
        step = size[1] / teeth
        left = [(step * .7 * (number % 2), number * step) for number in range(teeth + 1)]
        right = [(size[0] - step * .7 * (number % 2), number * step) for number in range(teeth, -1, -1)]
        ImageDraw.Draw(layer).polygon(left + right, fill=(*rgb(color), 205))
        self.over(layer, angle, x * self.w, y * self.h, .18)

    def torn(self, top: float, color, *, slope: float = 0.0, seed: int = 1, fiber: bool = True) -> None:
        """Papel rasgado cobrindo da altura ``top`` até embaixo. Só sobe e desce, para nunca sobrar buraco."""
        tweak = self.tweaks.get("e0", {})
        if tweak.get("off"):
            return
        color, top = tweak.get("color") or color, min(max(top + tweak.get("y", 0), .1), 1.1)
        self.count += 1
        self.parts.append(("e0", (0, round((top - abs(slope) / 2) * self.h), self.w, self.h)))
        chance, points = random.Random(seed), 220
        walk, line = 0.0, []
        for index in range(points + 1):
            walk = walk * .86 + chance.uniform(-.0042, .0042)
            line.append((index / points * self.w, (top + slope * (index / points - .5) + walk + chance.uniform(-.0012, .0012)) * self.h))
        if fiber:
            rough = [(x, y - self.unit * (1.1 + chance.uniform(0, .9))) for x, y in line]
            self.shape(lambda draw, by: draw.polygon([(x * by, (y - self.unit) * by) for x, y in rough] + [(self.w * by, self.h * by), (0, self.h * by)], fill=255),
                       "#000000", .35, .9)
            self.shape(lambda draw, by: draw.polygon([(x * by, y * by) for x, y in rough] + [(self.w * by, self.h * by), (0, self.h * by)], fill=255), "#f7f4ee")
        self.shape(lambda draw, by: draw.polygon([(x * by, y * by) for x, y in line] + [(self.w * by, self.h * by), (0, self.h * by)], fill=255), color)

    def burst(self, x: float, y: float, radius: float, color, spikes: int = 18, deep: float = .84, turn: float = 0) -> None:
        def draw(canvas, by):
            canvas.polygon([((x + math.cos(turn + math.pi * index / spikes) * radius * (1 if index % 2 == 0 else deep)) * by,
                             (y + math.sin(turn + math.pi * index / spikes) * radius * (1 if index % 2 == 0 else deep)) * by) for index in range(spikes * 2)], fill=255)
        self.shape(draw, color)

    def rays(self, x: float, y: float, color, amount: int = 16, alpha: float = .5) -> None:
        reach = math.hypot(self.w, self.h)

        def draw(canvas, by):
            for index in range(amount):
                one, two = (index * 2 * math.pi / amount, (index + .5) * 2 * math.pi / amount)
                canvas.polygon([(x * by, y * by), *(((x + math.cos(turn) * reach) * by, (y + math.sin(turn) * reach) * by) for turn in (one, two))], fill=255)
        self.shape(draw, color, alpha)

    def barcode(self, box, color="#111111") -> None:
        chance, x = random.Random(4), box[0]
        self.rect(box, "#ffffff")
        x += self.unit * .8
        bars = []
        while x < box[2] - self.unit * 1.2:
            wide = self.unit * chance.choice((.18, .3, .5))
            bars.append((x, wide))
            x += wide + self.unit * chance.choice((.2, .35))
        layer = Image.new("L", ((box[2] - box[0]) * 8, 1), 0)
        for x, wide in bars:
            ImageDraw.Draw(layer).line(((x - box[0]) * 8, 0, (x - box[0] + wide) * 8, 0), fill=255)
        high = box[3] - box[1] - 2 * round(self.unit * .7)
        layer = layer.resize((box[2] - box[0], 1), Image.Resampling.BOX).resize((box[2] - box[0], high), Image.Resampling.NEAREST)
        self.image.paste(rgb(color), (box[0], box[1] + round(self.unit * .7)), layer)

    def outline(self, color) -> None:
        """Contorno fino do último texto por cima da pessoa, para a palavra continuar legível."""
        if self.last:
            layer, at = self.last
            ring = ImageChops.subtract(layer, layer.filter(ImageFilter.MinFilter(max(1, round(self.unit * .28)) * 2 + 1)))
            self.image.paste(rgb(color), at, ring)


def painted(layer: Image.Image, color) -> Image.Image:
    """Troca a cor de um enfeite. O de uma cor só fica todo na cor nova; o de várias (código de barras) troca só o que é escuro."""
    data = np.asarray(layer, dtype=np.float32)
    alpha = data[..., 3:] / 255
    plain = data[..., :3] / np.maximum(alpha, 1 / 255)
    solid = plain[alpha[..., 0] > .95]
    bright = (plain @ np.array((.2126, .7152, .0722), dtype=np.float32))[..., None] / 255
    if not len(solid) or float(solid.std(axis=0).max()) < 6:
        bright = np.zeros_like(bright)
    made = (np.array(color, dtype=np.float32) * (1 - bright) + 255 * bright) * alpha
    return Image.fromarray(np.concatenate((made, data[..., 3:]), 2).clip(0, 255).astype(np.uint8), "RGBA")


def grow(mask: Image.Image, wide: int) -> Image.Image:
    """Engorda uma máscara com cantos redondos, rápido mesmo em foto grande."""
    by = max(1, wide // 6)
    small = mask.resize((max(1, mask.width // by), max(1, mask.height // by)), Image.Resampling.BOX)
    reach = wide / by
    soft = small.filter(ImageFilter.GaussianBlur(reach * .75))
    return ImageChops.lighter(soft.point(lambda value: min(255, max(0, round((value - 14) * 14)))).resize(mask.size, Image.Resampling.BICUBIC), mask)


# -- os modelos ------------------------------------------------------------------------------------------------

def title_behind(b: Board) -> None:
    b.cover()
    b.fade(.55, 0, "#000000", .35)
    b.write(b.texts[0], b.box(.03, .05, .97, .36), "Anton-400", b.ink)
    b.behind()
    b.outline(b.ink if "color" not in b.tweak(b.texts[0]) else b.tweak(b.texts[0])["color"])
    b.fade(.68, 1, "#000000", .75)
    b.write(b.texts[1], b.box(.08, .87, .92, .945), "Montserrat-800", "#ffffff", spread=.12, most=5.5)


def fashion(b: Board) -> None:
    words = b.texts[0].split() or [""]
    left, right = Piece(words[0], 0), Piece(" ".join(words[1:]) or words[0], 0)
    b.write(left, b.box(.015, .02, .33, .98), "Anton-400", b.ink, angle=90)
    b.write(right, b.box(.67, .02, .985, .98), "Anton-400", b.ink, angle=90)
    side = .2 if b.h < b.w * 1.4 else .02
    b.person(b.box(side, .12, 1 - side, 1), look="cinza", shadow=.35)
    b.write(b.texts[1], b.box(.3, .92, .7, .965), "Montserrat-800", b.pop, spread=.1, most=3.6, stroke=.12, edge=b.back)


def magazine(b: Board) -> None:
    b.cover()
    b.fade(.42, 0, "#000000", .32)
    b.write(b.texts[0], b.box(.03, .025, .97, .25), "PlayfairDisplay-900", b.ink, high="t")
    b.behind()
    b.fade(.5, 1, "#000000", .72)
    b.write(b.texts[1], b.box(.05, .66, .8, .8), "DMSerifDisplay-400", b.ink, align="l", lines=2, high="b", tight=1.05)
    b.part(lambda: b.rect(b.box(.05, .818, .17, .824), b.pop))
    b.write(b.texts[2], b.box(.05, .845, .7, .95), "Montserrat-500", b.ink, align="l", lines=3, most=3.4, high="t", tight=1.3)
    wide = b.unit * 17
    b.part(lambda: b.barcode((round(b.w * .95 - wide), round(b.h * .95 - wide * .55), round(b.w * .95), round(b.h * .95))))


def sticker(b: Board) -> None:
    x, y = b.w * .5, b.h * .52
    b.part(lambda: b.shape(lambda draw, by: draw.ellipse([value * by for value in (x - b.unit * 44, y - b.unit * 44, x + b.unit * 44, y + b.unit * 44)], fill=255), b.pop))
    dots = [(left, top) for left in range(4) for top in range(4)]
    for corner, turn in ((.05, .3), (.8, .74)):
        b.part(lambda: b.shape(lambda draw, by: [draw.ellipse([value * by for value in (corner * b.w + left * b.unit * 3.6, turn * b.h + top * b.unit * 3.6,
                                                                        corner * b.w + left * b.unit * 3.6 + b.unit, turn * b.h + top * b.unit * 3.6 + b.unit)], fill=255)
                                  for left, top in dots], b.ink, .85))
    b.write(b.texts[0], b.box(.04, .03, .96, .25), "Shrikhand-400", b.ink, stroke=.05, edge=b.back)
    b.person(b.box(.08, .2, .92, 1), outline=1.5, shadow=.4)
    band = b.box(.08, .86, .92, .95)
    b.tag(b.texts[1], band, b.ink, 5)
    b.write(b.texts[1], (band[0] + round(b.unit * 5), band[1], band[2] - round(b.unit * 5), band[3]), "Poppins-700", b.back, most=5)


def polaroid(b: Board) -> None:
    b.shape(lambda draw, by: [draw.line((0, row * by, b.w * by, row * by), fill=255, width=max(1, round(b.unit * .12 * by)))
                              for row in range(0, b.h, max(4, round(b.unit * 4.6)))], b.ink, .1)
    wide = min(b.w * .74, b.h * .54)
    b.card(.5, .415, wide, -4, 0, tall=1.12)
    b.part(lambda: b.tape(.5, .415 - wide * 1.42 / 2 / b.h, wide * .36, 5, b.pop))
    b.write(b.texts[0], b.box(.06, .78, .94, .91), "Caveat-700", b.ink, most=17)
    b.write(b.texts[1], b.box(.1, .915, .9, .955), "Poppins-500", b.ink, spread=.18, most=3)
    b.grain(.018)


def torn_paper(b: Board) -> None:
    b.photo(b.box(0, 0, 1, .72), fixed=True)
    b.torn(.62, b.back, slope=-.07)
    b.write(b.texts[0], b.box(.07, .7, .93, .84), "ArchivoBlack-400", b.ink, align="l", lines=2, tight=1.0)
    b.part(lambda: b.rect(b.box(.07, .862, .19, .87), b.pop))
    b.write(b.texts[1], b.box(.07, .885, .93, .955), "Poppins-500", b.ink, align="l", lines=2, most=3.8, high="t", tight=1.25)
    b.grain(.02)


def film(b: Board) -> None:
    b.image.paste(b.picture(b.size, 0).filter(ImageFilter.GaussianBlur(b.unit * 3)), (0, 0))
    b.image = ImageEnhance.Brightness(b.image).enhance(.5)
    wide = round(b.unit * 54)
    tall, side, gap = round(wide * .66), round(wide * .13), round(wide * .035)
    strip = Image.new("RGBA", (wide + 2 * side, (tall + gap) * 3 + gap), (16, 14, 14, 255))
    draw = ImageDraw.Draw(strip)
    hole = round(side * .5), round(side * .36)
    for row in range(0, strip.height, round(hole[1] * 1.9)):
        for left in (side / 2 - hole[0] / 2, wide + side * 1.5 - hole[0] / 2):
            draw.rounded_rectangle((left, row + hole[1] * .4, left + hole[0], row + hole[1] * 1.4), hole[1] * .25, fill=(240, 236, 226, 255))
    for number in range(3):
        strip.paste(b.picture((wide, tall), number, "filme"), (side, gap + number * (tall + gap)))

    def roll():
        b.over(strip, 9, b.w * .5, b.h * .5, .7)
        for number in range(3):
            y = b.h * .5 + (number - 1) * (tall + gap)
            b.spots.append((number, (round(b.w / 2 - wide / 2), round(y - tall / 2), round(b.w / 2 + wide / 2), round(y + tall / 2))))
    b.part(roll)
    b.write(b.texts[0], b.box(.05, .8, .95, .95), "PermanentMarker-400", b.pop, shadow=.7, most=15, high="b")


def windows(b: Board) -> None:
    rows = np.linspace(0, 1, b.h)[:, None, None]
    b.image = Image.fromarray(np.broadcast_to(np.array(rgb(b.back)) * (1 - rows) + np.array(rgb(b.pop)) * rows, (b.h, b.w, 3)).astype(np.uint8).copy())
    line = max(1, round(b.unit * .4))

    def window(box, index, name):
        head = round(b.unit * 5.2)
        left, top, right, down = box
        step = round(b.unit * 1.6)
        b.rect((left + step, top + step, right + step, down + step), "#1a1a1a")
        b.rect(box, "#1a1a1a")
        b.rect((left + line, top + line, right - line, top + head), "#f3efe4")
        draw = ImageDraw.Draw(b.image)
        for number in range(3):
            size = round(b.unit * 2.2)
            x = right - line - round(b.unit * 1.4) - (number + 1) * round(b.unit * 3)
            draw.rectangle((x, top + head / 2 - size / 2, x + size, top + head / 2 + size / 2), outline=(26, 26, 26), width=max(1, line // 2),
                           fill=rgb(b.pop) if number == 0 else None)
        b.write(name, (left + round(b.unit * 1.8), top + line, right - round(b.unit * 12), top + head), "VT323-400", "#1a1a1a", align="l", most=4.4)
        b.photo((left + line, top + head + line, right - line, down - line), index)

    b.part(lambda: window(b.box(.07, .2, .8, .72), 0, "foto_01.jpg"), "f0")
    b.part(lambda: window(b.box(.5, .6, .94, .86), 1, "foto_02.jpg"), "f1")
    b.write(b.texts[0], b.box(.06, .045, .94, .17), "Shrikhand-400", b.ink, stroke=.07, edge="#1a1a1a")
    note = b.box(.07, .78, .45, .88)
    b.tag(b.texts[1], (note[0] + line * 3, note[1] + line * 3, note[2] + line * 3, note[3] + line * 3), "#1a1a1a")
    b.tag(b.texts[1], note, "#1a1a1a")
    b.tag(b.texts[1], (note[0] + line, note[1] + line, note[2] - line, note[3] - line), "#ffffff")
    b.write(b.texts[1], (note[0] + line * 4, note[1] + line * 3, note[2] - line * 4, note[3] - line * 3), "VT323-400", "#1a1a1a", lines=2, most=6)


def player(b: Board) -> None:
    b.image.paste(b.picture(b.size, 0).filter(ImageFilter.GaussianBlur(b.unit * 5)), (0, 0))
    b.image = Image.blend(b.image, Image.new("RGB", b.size, rgb(b.back)), .45)
    wide = min(b.w * .78, b.h * .56)
    left, top = (b.w - wide) / 2, b.h * .5 - wide * .76
    b.photo((round(left), round(top), round(left + wide), round(top + wide)), radius=3.5)
    y = top + wide + b.unit * 4
    at = lambda one, up, two, low: (round(left + one * wide), round(y + up * b.unit), round(left + two * wide), round(y + low * b.unit))
    b.write(b.texts[0], at(0, 0, .85, 7), "Poppins-700", b.ink, align="l", most=6)
    b.write(b.texts[1], at(0, 7.6, .85, 11.6), "Poppins-500", blend(b.ink, b.back, .3), align="l", most=3.8)
    x, middle, size = left + wide * .95, y + b.unit * 5.2, b.unit * 2.7

    def heart(draw, by):
        draw.polygon([((x + size * .062 * 16 * math.sin(turn) ** 3) * by, (middle - size * .062 * (13 * math.cos(turn) - 5 * math.cos(2 * turn) - 2 * math.cos(3 * turn)
                     - math.cos(4 * turn))) * by) for turn in (index * math.pi / 40 for index in range(80))], fill=255)
    b.part(lambda: b.shape(heart, b.pop))
    dot = left + wide * .38, y + b.unit * 16

    def bar():
        b.rect(at(0, 15.6, 1, 16.4), b.ink, .4, .35)
        b.rect(at(0, 15.6, .38, 16.4), b.ink, .4)
        b.shape(lambda draw, by: draw.ellipse([value * by for value in (dot[0] - b.unit * 1.2, dot[1] - b.unit * 1.2, dot[0] + b.unit * 1.2, dot[1] + b.unit * 1.2)], fill=255), b.ink)
        b.write("1:12", at(0, 17.8, .3, 20.6), "Poppins-500", b.ink, align="l", most=2.7)
        b.write("3:08", at(.7, 17.8, 1, 20.6), "Poppins-500", b.ink, align="r", most=2.7)
    b.part(bar)
    center, low, u = b.w / 2, y + b.unit * 26, b.unit

    def buttons(draw, by):
        x, y = center, low
        draw.ellipse([value * by for value in (x - 5.2 * u, y - 5.2 * u, x + 5.2 * u, y + 5.2 * u)], fill=255)
        for bar in (-1.7, .5):
            draw.rounded_rectangle([value * by for value in (x + bar * u, y - 2.1 * u, x + (bar + 1.2) * u, y + 2.1 * u)], .3 * u * by, fill=0)
        for way in (-1, 1):
            for step in (12, 14.6):
                draw.polygon([((x + way * step * u) * by, (y - 2 * u) * by), ((x + way * step * u) * by, (y + 2 * u) * by), ((x + way * (step + 2.8) * u) * by, y * by)], fill=255)
    b.part(lambda: b.shape(buttons, b.ink))


def neon(b: Board) -> None:
    b.cover(0, "escura")
    b.image = Image.blend(b.image, Image.new("RGB", b.size, rgb(b.back)), .5)
    whole = b.cuts[0].getchannel("A")
    keep, b.photos = b.photos, [Image.merge("RGB", (whole,) * 3)]
    mask = b.picture(b.size, 0).convert("L")
    b.photos = keep
    edge = ImageChops.subtract(grow(mask, round(b.unit * 1.2)), mask)
    for blur, power in ((4, 2.2), (1.4, 1.6)):
        b.image.paste(rgb(b.pop), (0, 0), edge.filter(ImageFilter.GaussianBlur(b.unit * blur)).point(lambda value: min(255, round(value * power))))
    b.image.paste(blend(b.pop, "#ffffff", .75), (0, 0), edge)
    b.behind()
    b.fade(.6, 1, "#000000", .7)
    b.write(b.texts[0], b.box(.07, .74, .93, .9), "TiltNeon-400", blend(b.ink, "#ffffff", .5), glow=b.ink, most=17)
    b.write(b.texts[1], b.box(.1, .915, .9, .955), "Montserrat-500", "#ffffff", spread=.2, most=3)


def offer(b: Board) -> None:
    b.rays(b.w * .5, b.h * .55, blend(b.back, "#ffffff", .25), 14, .55)
    b.write(b.texts[0], b.box(.04, .035, .96, .24), "Anton-400", b.ink, shadow=.25)
    b.person(b.box(.06, .23, .94, .9), outline=1.3, shadow=.45, down=False)
    band = b.box(0, .86, 1, 1)
    b.part(lambda: b.rect(band, b.ink))
    b.write(b.texts[1], b.box(.05, .875, .56, .985), "Poppins-700", b.back, align="l", lines=2, most=5.4, tight=1.12)
    tweak = b.tweak(b.texts[3])  # a etiqueta anda com o preço; o texto de cima dela também
    x, y, radius = b.w * (.79 + tweak.get("x", 0)), b.h * (.8 + tweak.get("y", 0)), b.unit * 19 * tweak.get("size", 1)
    b.burst(x + b.unit * .8, y + b.unit * 1.1, radius, "#000000", 20, .87)
    b.burst(x, y, radius, b.pop, 20, .87)
    b.parts.append(("t3", tuple(map(round, (x - radius, y - radius, x + radius, y + radius)))))
    dark = "#111111" if light(b.pop) > .5 else "#ffffff"
    b.write(b.texts[2], tuple(map(round, (x - radius * .6, y - radius * .55, x + radius * .6, y - radius * .28))), "Poppins-700", dark, most=4)
    x, y, radius = b.w * .79, b.h * .8, b.unit * 19  # aqui o próprio texto já aplica a mexida
    b.write(b.texts[3], tuple(map(round, (x - radius * .74, y - radius * .28, x + radius * .74, y + radius * .42))), "Anton-400", dark)


def product(b: Board) -> None:
    card = b.box(.07, .06, .93, .66)
    b.photo(card, radius=5)
    b.write(b.texts[0], b.box(.07, .7, .93, .79), "Poppins-700", b.ink, align="l", most=8, lines=1)
    b.write(b.texts[1], b.box(.07, .8, .93, .87), "Poppins-500", blend(b.ink, b.back, .3), align="l", lines=2, most=3.5, high="t", tight=1.3)
    price = b.box(.07, .885, .52, .955)
    b.tag(b.texts[2], price, b.pop, 4)
    b.write(b.texts[2], (price[0] + round(b.unit * 3), price[1] + round(b.unit), price[2] - round(b.unit * 3), price[3] - round(b.unit)), "Poppins-700",
            "#ffffff" if light(b.pop) < .6 else "#111111", most=6.4)
    b.write(b.texts[3], b.box(.56, .885, .93, .955), "Poppins-500", b.ink, align="r", most=3.5)


def event(b: Board) -> None:
    b.cover(0, "escura")
    b.fade(.3, 1, b.back, .97)
    b.write(b.texts[0], b.box(.08, .47, .92, .66), "BebasNeue-400", b.ink, lines=2, tight=.95, align="l", high="b")
    b.part(lambda: b.rect(b.box(.08, .685, .92, .688), b.ink, alpha=.5))
    b.write(b.texts[1], b.box(.08, .715, .5, .83), "BebasNeue-400", b.pop, align="l", high="t")
    b.write(b.texts[2], b.box(.54, .72, .92, .83), "Montserrat-500", b.ink, align="l", lines=3, most=3.6, high="t", tight=1.3)
    button = b.box(.08, .87, .92, .945)
    b.tag(b.texts[3], button, b.pop, 2.4)
    b.write(b.texts[3], (button[0], button[1], button[2], button[3]), "Montserrat-800", "#111111" if light(b.pop) > .5 else "#ffffff", most=4.2, spread=.04)


def review(b: Board) -> None:
    card = b.box(.08, .2, .92, .87)

    def paper():
        b.shape(lambda draw, by: draw.rounded_rectangle([value * by for value in (card[0], card[1] + b.unit * 1.5, card[2], card[3] + b.unit * 1.5)], 6 * b.unit * by, fill=255),
                "#000000", .22, 2)
        b.rect(card, "#ffffff", 6)
    b.part(paper)
    size, x = round(b.unit * 30), b.w // 2
    top = card[1] - size // 2

    def face():
        b.shape(lambda draw, by: draw.ellipse([value * by for value in (x - size / 2 - b.unit * 1.4, top - b.unit * 1.4, x + size / 2 + b.unit * 1.4, top + size + b.unit * 1.4)], fill=255), "#ffffff")
        b.photo((x - size // 2, top, x + size // 2, top + size), radius=50)
    b.part(face, "f0")
    y, dark = card[1] + size / 2 + b.unit * 6.5, "#1c1c22"
    b.part(lambda: [b.burst(x + (index - 2) * b.unit * 7, y, b.unit * 3, b.pop, 5, .45, -math.pi / 2) for index in range(5)])
    b.write(b.texts[0], (card[0] + round(b.unit * 6), round(y + b.unit * 6), card[2] - round(b.unit * 6), card[3] - round(b.unit * 15)), "Poppins-500", dark, lines=8,
            most=5.4, tight=1.32)
    b.write(b.texts[1], (card[0] + round(b.unit * 6), card[3] - round(b.unit * 12), card[2] - round(b.unit * 6), card[3] - round(b.unit * 6)), "Poppins-700", b.back
            if light(b.back) < .6 else dark, most=4)


def before_after(b: Board) -> None:
    half, line = b.w // 2, max(2, round(b.unit * .5))
    b.photo((0, 0, half, b.h), 0, fixed=True)
    b.photo((half, 0, b.w, b.h), 1, fixed=True)
    b.part(lambda: b.rect((half - line, 0, half + line, b.h), "#ffffff"))
    b.fade(.7, 1, "#000000", .6)
    x, y, size = half, b.h * .5, b.unit * 5.5

    def arrows(draw, by):
        for way in (-1, 1):
            draw.polygon([((x + way * size * .22) * by, (y - size * .32) * by), ((x + way * size * .22) * by, (y + size * .32) * by), ((x + way * size * .62) * by, y * by)], fill=255)

    def knob():
        b.shape(lambda draw, by: draw.ellipse([value * by for value in (x - size, y - size, x + size, y + size)], fill=255), "#ffffff")
        b.shape(arrows, "#1a1a1a")
    b.part(knob)
    for text, left, color in ((b.texts[0], .05, "#1a1a1a"), (b.texts[1], .55, b.pop)):
        tag = b.box(left, .05, left + .4, .115)
        b.tag(text, tag, color, 3)
        b.write(text, (tag[0] + round(b.unit * 3), tag[1] + round(b.unit), tag[2] - round(b.unit * 3), tag[3] - round(b.unit)), "Montserrat-800",
                "#ffffff" if light(color) < .6 else "#111111", most=4.4, spread=.06)
    b.write(b.texts[2], b.box(.07, .85, .93, .95), "Anton-400", b.ink, shadow=.6, most=12)


def memories(b: Board) -> None:
    wide = min(b.w * .5, b.h * .4)
    for index, (x, y, turn) in enumerate(((.28, .255, 7), (.72, .28, -6), (.3, .6, -8), (.7, .63, 5))):
        b.card(x, y, wide, turn, index, foot=.17, tall=.98)
    b.part(lambda: b.tape(.28, .255 - wide * .6 / b.h, wide * .4, 4, b.pop))
    b.part(lambda: b.tape(.72, .28 - wide * .6 / b.h, wide * .4, -9, b.pop))
    band = b.box(.1, .84, .9, .955)
    b.write(b.texts[0], band, "Pacifico-400", b.ink, most=12)
    b.grain(.018)


def newspaper(b: Board) -> None:
    b.write(b.texts[0], b.box(.06, .03, .94, .13), "UnifrakturCook-700", b.ink)
    for y, thick in ((.145, .35), (.185, .2)):
        b.part(lambda: ImageDraw.Draw(b.image).rectangle((b.w * .06, b.h * y, b.w * .94, b.h * y + b.unit * thick), fill=rgb(b.ink)))
    b.write(b.texts[1], b.box(.06, .15, .94, .183), "LibreBaskerville-400", b.ink, most=2.4, spread=.05)
    b.write(b.texts[2], b.box(.06, .205, .94, .36), "PlayfairDisplay-900", b.ink, lines=2, tight=1.02)
    b.photo(b.box(.06, .385, .94, .8), look="cinza")
    columns, words, tweak = 3, (b.texts[3] + " ") * 12, b.tweak(b.texts[3])
    wide = .88 / columns
    shift = tweak.get("x", 0), tweak.get("y", 0)
    if b.texts[3].strip():
        b.words[3] = [b.box(.06 + shift[0], .822 + shift[1], .94 + shift[0], .965 + shift[1])]
    for index in range(columns):
        left = .06 + index * wide + .008
        b.column(words[index * 90:], b.box(left + shift[0], .822 + shift[1], left + wide - .016 + shift[0], .965 + shift[1]), tweak)
    b.image = Image.blend(b.image, Image.new("RGB", b.size, rgb(b.back)), .1)
    b.grain(.028)


def _column(b: Board, text: str, box, tweak: dict) -> None:
    size = max(6, round(b.unit * 1.75 * tweak.get("size", 1)))
    face, y = letter(tweak.get("font") or "LibreBaskerville-400", size), box[1]
    text = text.split(" ", 1)[-1]
    for row in b.wrap(text, face, box[2] - box[0], 0):
        if y + size * 1.4 > box[3]:
            break
        ImageDraw.Draw(b.image).text((box[0], y), row, font=face, fill=rgb(tweak.get("color") or b.ink))
        y += size * 1.4


Board.column = _column


def arch(b: Board) -> None:
    box = b.box(.2, .09, .8, .67)
    room = (box[2] - box[0]) * 2, (box[3] - box[1]) * 2
    mask = Image.new("L", room, 0)
    draw = ImageDraw.Draw(mask)
    draw.ellipse((0, 0, room[0] - 1, room[0] - 1), fill=255)
    draw.rectangle((0, room[0] // 2, *room), fill=255)
    grown = [box[0] - round(b.unit * 2.4), box[1] - round(b.unit * 2.4), box[2] + round(b.unit * 2.4), box[3] + round(b.unit * 2.4)]
    ring = max(1, round(b.unit * .35))

    def line(canvas, by):
        for inside, fill in ((0, 255), (ring, 0)):
            left, top, right, down = (grown[0] + inside) * by, (grown[1] + inside) * by, (grown[2] - inside) * by, (grown[3] - inside) * by
            canvas.ellipse((left, top, right, top + right - left), fill=fill)
            canvas.rectangle((left, top + (right - left) / 2, right, down), fill=fill)
    b.part(lambda: (b.shape(line, b.pop), b.photo(box, mask=mask)), "f0")
    b.write(b.texts[0], b.box(.07, .73, .93, .85), "PlayfairDisplay-500", b.ink, most=13)
    b.write(b.texts[1], b.box(.12, .87, .88, .93), "Montserrat-500", b.ink, spread=.22, most=3)


def quote(b: Board) -> None:
    b.cover(0, "escura")
    b.image = Image.blend(b.image, Image.new("RGB", b.size, rgb(b.back)), .35)
    b.part(lambda: b.write("“", b.box(.08, .1, .4, .42), "PlayfairDisplay-900", b.pop, align="l", high="t"))
    b.write(b.texts[0], b.box(.09, .3, .91, .74), "PlayfairDisplay-500", b.ink, align="l", lines=7, tight=1.2, most=11)
    b.part(lambda: b.rect(b.box(.09, .79, .2, .794), b.pop))
    b.write(b.texts[1], b.box(.09, .815, .91, .855), "Montserrat-500", b.ink, align="l", spread=.08, most=3.6)


def birthday(b: Board) -> None:
    chance, colors = random.Random(11), (b.pop, b.ink, "#ffffff", "#ffd43b", "#4dabf7")
    x, y, radius = b.w * .5, b.h * .43, b.unit * 34
    for color in colors:
        def draw(canvas, by, color=color):
            for _ in range(26):
                left, top, size, turn = chance.random() * b.w, chance.random() * b.h, b.unit * chance.uniform(.8, 1.9), chance.random() * 3.1
                if top > b.h * .72 and .04 * b.w < left < .96 * b.w:
                    continue  # aqui fica o texto
                if chance.random() < .5:
                    canvas.ellipse([value * by for value in (left, top, left + size, top + size)], fill=255)
                else:
                    cos, sin = math.cos(turn) * size, math.sin(turn) * size
                    canvas.polygon([(v * by, z * by) for v, z in ((left - cos + sin * .4, top - sin - cos * .4), (left + cos + sin * .4, top + sin - cos * .4),
                                                                  (left + cos - sin * .4, top + sin + cos * .4), (left - cos - sin * .4, top - sin + cos * .4))], fill=255)
        b.shape(draw, color)

    def medal():
        b.burst(x, y, radius * 1.17, b.pop, 26, .93)
        b.shape(lambda draw, by: draw.ellipse([value * by for value in (x - radius * 1.04, y - radius * 1.04, x + radius * 1.04, y + radius * 1.04)], fill=255), "#ffffff")
        b.photo(tuple(map(round, (x - radius, y - radius, x + radius, y + radius))), radius=50)
    b.part(medal, "f0")
    b.write(b.texts[0], b.box(.05, .75, .95, .86), "Lobster-400", b.ink, stroke=.09, edge=b.back, most=14)
    b.write(b.texts[1], b.box(.05, .87, .95, .95), "Poppins-700", b.ink, most=5.6, stroke=.14, edge=b.back)


def stamps(b: Board) -> None:
    wide = min(b.w * .4, b.h * .32)
    tall = wide * 1.02
    for index, (x, y, turn) in enumerate(((.27, .24, -3), (.73, .22, 4), (.27, .58, 3), (.73, .56, -4))):
        layer = Image.new("RGBA", (round(wide), round(tall)), (250, 247, 240, 255))
        hole, draw = wide / 26, ImageDraw.Draw(layer)
        for along in range(14):
            place = along * wide / 13
            for spot in ((place, 0), (place, tall), (0, place * tall / wide), (wide, place * tall / wide)):
                draw.ellipse((spot[0] - hole, spot[1] - hole, spot[0] + hole, spot[1] + hole), fill=(0, 0, 0, 0))
        side = round(wide * .085)
        layer.paste(b.picture((round(wide) - 2 * side, round(tall) - 2 * side), index), (side, side))
        b.part(lambda: (b.over(layer, turn, x * b.w, y * b.h, .4), b.spots.append((index, tuple(map(round, (
            x * b.w - wide / 2, y * b.h - tall / 2, x * b.w + wide / 2, y * b.h + tall / 2)))))), f"f{index}")
    b.write(b.texts[0], b.box(.05, .78, .95, .895), "Righteous-400", b.ink, most=13)
    b.write(b.texts[1], b.box(.1, .905, .9, .95), "Poppins-500", b.pop, spread=.16, most=3.2)


FORMS = {"reta": 0, "redonda": 6, "circulo": 50}  # cantos da foto, no modelo começado do zero


def blank(b: Board) -> None:
    """Começado do zero: fundo liso e cada foto num quadro solto."""
    for index in range(len(b.photos)):
        tweak = b.tweaks.get(f"f{index}", {})
        if tweak.get("off"):
            continue
        if tweak.get("form") == "fundo":
            b.cover(index)
            continue
        form, wide = tweak.get("form", "redonda"), b.w * .62 * tweak.get("size", 1)
        photo = b.photos[index]
        tall = wide if form == "circulo" else min(wide * photo.height / photo.width, wide * 1.5)
        room = max(4, round(wide)), max(4, round(tall))
        mask = Image.new("L", (room[0] * 2, room[1] * 2), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, room[0] * 2 - 1, room[1] * 2 - 1), min(room) if form == "circulo" else FORMS[form] * b.unit, fill=255)
        layer = b.picture(room, index).convert("RGBA")
        layer.putalpha(mask.resize(room, Image.Resampling.BOX))
        x, y = b.w * (.5 + index % 3 * .06 + tweak.get("x", 0)), b.h * (.46 + index % 3 * .06 + tweak.get("y", 0))
        b.over(layer, tweak.get("turn", 0), x, y, .3)
        b.spots.append((index, (round(x - room[0] / 2), round(y - room[1] / 2), round(x + room[0] / 2), round(y + room[1] / 2))))
        b.parts.append((f"f{index}", b.spots[-1][1]))


DARK, CREAM = ("#101014", "#ffffff", "#ff3b3b"), ("#f3ece0", "#2b2320", "#c8643c")
DESIGNS = [Design(*item) for item in (
    ("Título atrás de você", "Pessoa", (("Título", "VERÃO"), ("Embaixo", "NOVA COLEÇÃO")), (DARK, ("#000000", "#ffe14d", "#ff3b3b"), ("#000000", "#ff5a5f", "#ffffff"), ("#000000", "#b8ff5c", "#ffffff")), title_behind, 1, True),
    ("Pôster de moda", "Pessoa", (("Duas palavras", "NOVA MODA"), ("Embaixo", "@seuperfil")), (("#f2a7a0", "#24201f", "#24201f"), ("#ffd23f", "#1b1b1b", "#1b1b1b"), ("#b9e0d2", "#133b34", "#133b34"), ("#1b1b1f", "#ff4d3d", "#ffffff")), fashion, 1, True),
    ("Capa de revista", "Pessoa", (("Nome da revista", "ESTILO"), ("Chamada", "Do seu jeito, todo dia"), ("Texto pequeno", "As escolhas que mudaram a rotina e o olhar sobre si")), (DARK, ("#000000", "#ffe9c9", "#e8a33d"), ("#000000", "#ff8fa3", "#ffffff")), magazine, 1, True),
    ("Adesivo recortado", "Pessoa", (("Título", "Oi, cheguei!"), ("Embaixo", "Vem ver o que preparei")), (("#ffd84d", "#31204d", "#ff7ac6"), ("#8be0ff", "#14213d", "#ffcf33"), ("#ff8a5c", "#ffffff", "#ffd84d"), ("#1f1d36", "#ffffff", "#7c5cff")), sticker, 1, True),
    ("Contorno de neon", "Pessoa", (("Título", "Sexta à noite"), ("Embaixo", "NOS VEMOS LÁ")), (("#12061f", "#ff4fd8", "#27e1ff"), ("#04140c", "#5dff9b", "#5dff9b"), ("#1a0508", "#ff5a3c", "#ffd23f")), neon, 1, True),
    ("Oferta com etiqueta", "Vendas", (("Título", "SUPER OFERTA"), ("Embaixo", "Só até domingo"), ("Acima do preço", "POR APENAS"), ("Preço", "R$ 99")), (("#e02424", "#ffffff", "#ffd60a"), ("#ff7a00", "#ffffff", "#111111"), ("#0b5fff", "#ffffff", "#ffd60a"), ("#111114", "#ffffff", "#22e07a")), offer, 1, True),
    ("Produto e preço", "Vendas", (("Nome", "Bolo de pote"), ("Descrição", "Chocolate com morango, feito no dia"), ("Preço", "R$ 14,90"), ("Ao lado", "Peça no direct")), (("#ffffff", "#17171c", "#e0245e"), CREAM, ("#15151a", "#ffffff", "#ffb020"), ("#e7f3ec", "#123d2b", "#1f8f5f")), product),
    ("Papel rasgado", "Vendas", (("Título", "Chegou novidade"), ("Texto", "Passe aqui e venha conhecer de perto")), (("#ffd43b", "#1b1b1b", "#e03131"), CREAM, ("#1d1d22", "#ffffff", "#ff4d4d"), ("#cfe3ff", "#0c2a57", "#ff6b3d")), torn_paper),
    ("Depoimento", "Vendas", (("O que disseram", "Atendimento ótimo e chegou antes do prazo. Já quero comprar de novo!"), ("Quem disse", "Cliente satisfeita")), (("#6d5dfc", "#ffffff", "#ffb800"), ("#0f8a6a", "#ffffff", "#ffb800"), ("#f6c9bd", "#1c1c22", "#f08a24"), ("#17171c", "#ffffff", "#ffb800")), review),
    ("Antes e depois", "Vendas", (("Lado esquerdo", "ANTES"), ("Lado direito", "DEPOIS"), ("Embaixo", "OLHA A DIFERENÇA")), (("#000000", "#ffffff", "#e02424"), ("#000000", "#ffffff", "#12b76a"), ("#000000", "#ffe14d", "#ffe14d")), before_after, 2),
    ("Evento", "Vendas", (("Nome do evento", "Noite de música ao vivo"), ("Data", "20 SET"), ("Onde e quando", "Sábado, 20h\nRua das Flores, 100"), ("Botão", "GARANTA SEU LUGAR")), (("#0d0d12", "#ffffff", "#ffcc33"), ("#1a0730", "#ffffff", "#ff4fa3"), ("#04211d", "#f3fff9", "#35e0a1")), event),
    ("Polaroid com fita", "Memórias", (("Escrito à mão", "um dia para guardar"), ("Embaixo", "JANEIRO")), (CREAM, ("#dfe9e2", "#24382c", "#f2b8a0"), ("#f8d7dc", "#4a1f2b", "#fff3c4"), ("#2c2a30", "#f5efe6", "#d9b36c")), polaroid),
    ("Quatro lembranças", "Memórias", (("Título", "Melhores momentos"),), (("#8a7768", "#fff8ec", "#f0c987"), CREAM, ("#a9c6c0", "#143b38", "#ffe6a7"), ("#2a2730", "#ffffff", "#ff9eb5")), memories, 4),
    ("Tira de filme", "Memórias", (("Título", "nosso verão"),), (("#101010", "#ffffff", "#ffffff"), ("#101010", "#ffffff", "#ffd84d"), ("#101010", "#ffffff", "#ff7a6b")), film, 3),
    ("Selos de viagem", "Memórias", (("Título", "Diário de viagem"), ("Embaixo", "LUGARES QUE EU AMEI")), (("#26483f", "#fff6e2", "#f0b65a"), CREAM, ("#21304f", "#ffffff", "#ff9b7a"), ("#e9b7a5", "#4b1f16", "#8f3a26")), stamps, 4),
    ("Aniversário", "Memórias", (("Título", "Feliz aniversário!"), ("Nome", "Hoje o dia é seu")), (("#3a1c71", "#ffffff", "#ff5fa2"), ("#ffe3ec", "#c2255c", "#ff8fb1"), ("#0b3954", "#ffffff", "#ffb703")), birthday),
    ("Arco elegante", "Estilo", (("Título", "Um novo começo"), ("Embaixo", "FEITO COM CARINHO")), (CREAM, ("#e4e7df", "#2e3a2f", "#8a9a7b"), ("#1f1c1a", "#f4e9da", "#c9a26a"), ("#f7e1de", "#5b2733", "#b5566b")), arch),
    ("Música tocando", "Estilo", (("Música", "A nossa música"), ("Artista", "Você e eu")), (("#141418", "#ffffff", "#ff3b5c"), ("#3b1640", "#ffffff", "#ff7ad9"), ("#0c2b36", "#ffffff", "#1ed760")), player),
    ("Janelas antigas", "Estilo", (("Título", "Adorei!"), ("Recado", "salvar para sempre?")), (("#ff9a3d", "#ff7ad1", "#ff4d8d"), ("#7ee0ff", "#fff36b", "#7a6bff"), ("#c5b3ff", "#ffffff", "#ff9ecb")), windows, 2),
    ("Jornal", "Estilo", (("Nome do jornal", "O Diário"), ("Linha", "EDIÇÃO ESPECIAL"), ("Manchete", "Todo mundo só fala nisso"), ("Notícia", "Quem estava por perto parou para olhar e a notícia correu a cidade antes do fim da tarde.")), (("#efe8d8", "#1b1916", "#1b1916"), ("#f6f6f4", "#111111", "#111111"), ("#f3d9d3", "#2a1512", "#2a1512")), newspaper),
    ("Frase marcante", "Estilo", (("Frase", "Comece de onde você está, com o que você tem."), ("Quem disse", "seu nome")), (("#101014", "#ffffff", "#ffcc33"), ("#1c2b24", "#f4fbf5", "#8fe3b0"), ("#2b1320", "#fff0f5", "#ff8fb3")), quote),
)]
BLANK = Design("Começar do zero", "Meus", (("Texto 1", "Escreva aqui"),), (("#ffffff", "#17171c", "#e0245e"), ("#101014", "#ffffff", "#ff3b3b"), CREAM, ("#ffd84d", "#31204d", "#ff7ac6"), ("#8be0ff", "#14213d", "#ffcf33")),
               blank, 1, False, 0, {"t0": {"y": .36}}, True)
KINDS = tuple(dict.fromkeys(item.kind for item in DESIGNS))


def find(name: str) -> Design:
    return next(item for item in DESIGNS if item.name == name)


def size_of(shape: str, edge: int = EDGE) -> tuple[int, int]:
    return edge, round(edge / SHAPES[shape])


def make(design: Design, size, photos, cuts=(), texts=None, colors=None, slots=None, tweaks=None) -> Board:
    """Desenha. ``cuts``: pessoa recortada (RGBA) de cada foto, ou None. O resultado está em ``.image``; ``.spots`` diz onde cada foto caiu."""
    texts = list(texts or ())
    texts += [sample for _name, sample in design.fields[len(texts):]]
    cuts = list(cuts) or [None] * len(photos)
    drawn = design.drawn if design.drawn >= 0 else len(design.fields)
    if design.cut and cuts[0] is None:
        cuts[0] = photos[0].convert("RGBA")
    board = Board(size, [photo.convert("RGB") for photo in photos], cuts, texts, colors or design.colors[0], slots or {}, design.tweaks if tweaks is None else tweaks)
    design.draw(board)
    late, board.late = board.late, None
    for action in late:
        action()
    for text in board.texts[drawn:]:  # os que a pessoa pôs
        board.write(text, board.box(.08, .4, .92, .6), "Montserrat-800", board.ink, lines=4, most=9, tight=1.15, shadow=.3 if light(board.ink) > .5 else 0)
    return board
