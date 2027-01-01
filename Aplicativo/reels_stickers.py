"""Figurinhas, setas e "esconder" para o vídeo e para a foto. Só desenho: nada aqui toca na tela."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import math
import os
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

import reels_emoji

MAX_STICKERS = 12
FINE, MOST = 3, 2000  # desenha maior e reduz (borda lisa), mas nunca acima disto: figura enorme encheria a memória

# nome na tela -> (tipo, o que desenha)
KINDS = {"Seta": "seta", "Seta curva": "curva", "Círculo": "circulo", "Quadro": "quadro", "Risco": "risco",
         "Certo": "certo", "Errado": "errado", "Estrela": "estrela", "Coração": "coracao", "Balão": "balao",
         "Esconder": "esconder"}
EMOJIS = tuple("😂 🤣 😍 🥰 😎 😱 🤔 😭 😡 🤯 🥳 😴 👀 👇 👆 👉 👈 👍 👎 👏 🙏 💪 🔥 ✨ ⭐ 💯 ❤️ 💔 💰 🎉 🎁 🎵 📍 🛒 ⚠️".split())
COLORS = ("#ff3b3b", "#ffd43b", "#ffffff", "#111111", "#37b24d", "#4dabf7", "#f06bbd")


@dataclass(frozen=True)
class Sticker:
    """Posição e tamanho em partes da imagem, para valer em qualquer resolução. Os tempos só valem no vídeo."""
    kind: str = "seta"  # um dos valores de KINDS, "emoji" ou "imagem"
    x: float = .5  # centro
    y: float = .5
    size: int = 25  # largura, em % do lado menor
    turn: int = 0  # graus, sentido do relógio
    color: str = "#ff3b3b"
    content: str = ""  # o emoji, ou o caminho da imagem
    start: float = 0.0
    end: float = 5.0
    shown: bool = True  # o olho da lista de camadas


def visible(sticker: Sticker, moment: float | None) -> bool:
    return sticker.shown and (moment is None or sticker.start <= moment < sticker.end)


def picture_ok(path) -> bool:
    try:
        with Image.open(path) as opened:
            opened.verify()
        return True
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return False


def missing(stickers) -> list[str]:
    """Imagens escolhidas que não abrem mais: não salvar sem avisar."""
    return [Path(item.content).name for item in stickers if item.kind == "imagem" and not picture_ok(item.content)]


def _line(draw, points, width, color) -> None:
    draw.line(points, fill=color, width=width, joint="curve")
    for x, y in points:
        draw.ellipse((x - width / 2, y - width / 2, x + width / 2, y + width / 2), fill=color)


def _head(draw, tip, angle, length, width, color) -> None:
    for side in (-1, 1):
        way = angle + math.pi + side * math.radians(38)
        _line(draw, [tip, (tip[0] + math.cos(way) * length, tip[1] + math.sin(way) * length)], width, color)


def _shape(kind: str, n: int, color) -> Image.Image:
    """Desenho num quadrado de lado n, com folga para o contorno."""
    image = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    draw, w = ImageDraw.Draw(image), max(2, round(n * .1))
    a, b, c = n * .12, n * .88, n / 2
    if kind == "seta":
        _line(draw, [(a, c), (b, c)], w, color)
        _head(draw, (b, c), 0, n * .3, w, color)
    elif kind == "curva":
        path = [(n * ((1 - t) ** 2 * .15 + 2 * t * (1 - t) * .18 + t * t * .86),
                 n * ((1 - t) ** 2 * .84 + 2 * t * (1 - t) * .28 + t * t * .36)) for t in (i / 24 for i in range(25))]
        _line(draw, path, w, color)
        _head(draw, path[-1], math.atan2(path[-1][1] - path[-3][1], path[-1][0] - path[-3][0]), n * .28, w, color)
    elif kind == "circulo":
        draw.ellipse((n * .07, n * .07, n * .93, n * .93), outline=color, width=round(n * .07))
    elif kind == "quadro":
        draw.rounded_rectangle((n * .06, n * .22, n * .94, n * .78), radius=n * .07, outline=color, width=round(n * .06))
    elif kind == "risco":
        _line(draw, [(a, c), (b, c)], round(n * .08), color)
    elif kind == "certo":
        _line(draw, [(n * .16, n * .55), (n * .4, n * .78), (n * .84, n * .24)], round(n * .13), color)
    elif kind == "errado":
        for ends in (((.2, .2), (.8, .8)), ((.8, .2), (.2, .8))):
            _line(draw, [(x * n, y * n) for x, y in ends], round(n * .13), color)
    elif kind == "estrela":
        draw.polygon([(c + math.sin(i * math.pi / 5) * n * (.43 if i % 2 == 0 else .19),
                       n * .53 - math.cos(i * math.pi / 5) * n * (.43 if i % 2 == 0 else .19)) for i in range(10)], fill=color)
    elif kind == "coracao":
        draw.polygon([(c + 16 * math.sin(t) ** 3 * n * .026,
                       n * .46 - (13 * math.cos(t) - 5 * math.cos(2 * t) - 2 * math.cos(3 * t) - math.cos(4 * t)) * n * .026)
                      for t in (i * math.tau / 90 for i in range(90))], fill=color)
    elif kind == "balao":
        draw.rounded_rectangle((n * .06, n * .16, n * .94, n * .68), radius=n * .16, fill=color)
        draw.polygon([(n * .26, n * .64), (n * .48, n * .64), (n * .22, n * .88)], fill=color)
    return image


def _outlined(image: Image.Image, color: str) -> Image.Image:
    """Borda clara ou escura em volta, para aparecer em qualquer fundo."""
    red, green, blue = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    edge = (0, 0, 0, 255) if red * .3 + green * .59 + blue * .11 > 150 else (255, 255, 255, 255)
    alpha = image.getchannel("A")
    grown = alpha.filter(ImageFilter.GaussianBlur(image.width * .012)).point(lambda value: min(255, value * 12))
    under = Image.new("RGBA", image.size, edge)
    under.putalpha(grown)
    under.alpha_composite(image)
    return under


def drawn(kind: str, content: str, color: str, turn: int, side: int) -> Image.Image:
    """A figurinha sozinha, já virada, em fundo transparente. Guarda só as do tamanho da tela."""
    return (_kept if side <= 700 else _drawn)(kind, content, color, turn, side)


def _drawn(kind: str, content: str, color: str, turn: int, side: int) -> Image.Image:
    if kind == "imagem":
        try:
            with Image.open(content) as opened:
                image = ImageOps.exif_transpose(opened).convert("RGBA")
        except (OSError, ValueError, SyntaxError):  # sumiu no meio da edição; quem salva confere com missing()
            return Image.new("RGBA", (side, side), (0, 0, 0, 0))
        image = ImageOps.contain(image, (side, side * 3), Image.Resampling.LANCZOS)
    elif kind == "emoji":
        image = reels_emoji.fit(content, round(side * .94))
        if image is not None:
            return image.rotate(-turn, Image.Resampling.BICUBIC, expand=True) if turn % 360 else image
        font = ImageFont.truetype(str(Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "seguiemj.ttf"), max(8, round(side * .8)))
        big = Image.new("RGBA", (side * 2, side * 2), (0, 0, 0, 0))
        ImageDraw.Draw(big).text((side, side), content, font=font, anchor="mm", embedded_color=True)
        box = big.getbbox()
        image = big.crop(box) if box else big
    else:
        image = _outlined(_shape(kind, min(side * FINE, max(side, MOST)), color), color).resize((side, side), Image.Resampling.LANCZOS)
    return image.rotate(-turn, Image.Resampling.BICUBIC, expand=True) if turn % 360 else image


_kept = lru_cache(maxsize=2 * MAX_STICKERS)(_drawn)


def side_of(sticker: Sticker, size: tuple[int, int]) -> int:
    return max(12, round(min(size) * sticker.size / 100))


def box_of(sticker: Sticker, size: tuple[int, int]) -> tuple[int, int, int, int]:
    """Área ocupada (esquerda, topo, direita, base), presa à imagem; serve para clicar e para "Esconder"."""
    if sticker.kind == "esconder":
        wide = high = side_of(sticker, size)
    else:
        wide, high = drawn(sticker.kind, sticker.content, sticker.color, sticker.turn, side_of(sticker, size)).size
    left, top = round(sticker.x * size[0] - wide / 2), round(sticker.y * size[1] - high / 2)
    return max(0, left), max(0, top), min(size[0], left + wide), min(size[1], top + high)


def cells(box) -> int:
    """Lado de cada quadradinho do "Esconder": grande o bastante para não dar para ler nem reconhecer."""
    return max(6, round(max(box[2] - box[0], box[3] - box[1]) / 7))


def hidden(image: Image.Image, sticker: Sticker) -> Image.Image:
    """Quadriculado que apaga o detalhe de verdade (média dos pontos), diferente de um desfoque leve."""
    box = box_of(sticker, image.size)
    if box[2] - box[0] < 2 or box[3] - box[1] < 2:
        return image
    part, cell = image.crop(box), cells(box)
    small = part.resize((max(1, part.width // cell), max(1, part.height // cell)), Image.Resampling.BOX)
    made = image.copy()
    made.paste(small.resize(part.size, Image.Resampling.NEAREST), box[:2])
    return made


def layer(stickers, size: tuple[int, int], moment: float | None = None) -> Image.Image:
    """Todas as figurinhas (menos "Esconder") em fundo transparente, do tamanho do quadro."""
    made = Image.new("RGBA", size, (0, 0, 0, 0))
    for item in stickers:
        if item.kind != "esconder" and visible(item, moment):
            _stick(made, item)
    return made


def _stick(made: Image.Image, item: Sticker) -> None:
    """Cola uma figurinha em ``made``, cortando o que passa da beirada."""
    image = drawn(item.kind, item.content, item.color, item.turn, side_of(item, made.size))
    left, top = round(item.x * made.width - image.width / 2), round(item.y * made.height - image.height / 2)
    part = image.crop((max(0, -left), max(0, -top), min(image.width, made.width - left), min(image.height, made.height - top)))
    if part.width and part.height:
        spot = max(0, left), max(0, top)
        made.alpha_composite(part, spot) if made.mode == "RGBA" else made.paste(part, spot, part)


def put(image: Image.Image, stickers, moment: float | None = None) -> Image.Image:
    """A imagem com as figurinhas. Primeiro esconde, depois cola por cima."""
    for item in stickers:
        if item.kind == "esconder" and visible(item, moment):
            image = hidden(image, item)
    seen = [item for item in stickers if item.kind != "esconder" and visible(item, moment)]
    if not seen:
        return image
    made = image.copy() if image.mode == "RGBA" else image.convert("RGB")
    if made is image:
        made = image.copy()
    for item in seen:
        _stick(made, item)
    return made


def touched(stickers, point: tuple[float, float], size: tuple[int, int], moment: float | None = None) -> int | None:
    """Qual figurinha está neste ponto da imagem (a de cima primeiro)."""
    for index in range(len(stickers) - 1, -1, -1):
        item = stickers[index]
        if visible(item, moment):
            left, top, right, bottom = box_of(item, size)
            if left <= point[0] <= right and top <= point[1] <= bottom:
                return index
    return None
