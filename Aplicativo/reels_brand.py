"""Minha marca: logo, três cores, letra, @ e rodapé, guardados uma vez e aplicados com um clique.

Só motor, sem tela. Fica em ``Filtros/Marca``; as peças prontas viram figurinhas comuns (``reels_stickers``), na foto e no vídeo.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from functools import lru_cache
import hashlib
import io
import json
import os
from pathlib import Path
import re
import tempfile

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

import reels_fonts
from reels_stickers import Sticker

CORNERS = {"cima_esquerda": "Em cima, à esquerda", "cima_direita": "Em cima, à direita",
           "baixo_esquerda": "Embaixo, à esquerda", "baixo_direita": "Embaixo, à direita", "baixo_centro": "Embaixo, no meio"}
COLORS = ("#111111", "#ffffff", "#ffcc00")  # fundo, letra, destaque
SPARE_FONT = Path(__file__).resolve().parent / "letras" / "Montserrat-800.ttf"
LOGO_EDGE = 1000
HANDLE_PX = 120  # altura da letra no PNG do @: grande, para continuar nítido em 4K


@dataclass(frozen=True)
class Brand:
    logo: str = ""  # caminho da imagem
    colors: tuple = COLORS
    font: str = ""  # nome como em reels_fonts
    handle: str = ""  # o @
    footer: str = ""
    corner: str = "baixo_direita"
    size: int = 18  # largura do logo, em % do lado menor
    fade: int = 0  # transparência, 0 a 80
    no_white: bool = False  # tirar o fundo branco do logo


def folder_of(root) -> Path:
    return Path(root) / "Filtros" / "Marca"


def ours(root, path) -> bool:
    """Esta figurinha é uma peça da marca?"""
    path = Path(path)
    return path.name.startswith("peca-") and path.parent == folder_of(root)


def _hex(color, spare: str) -> str:
    return color.lower() if isinstance(color, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", color) else spare


def _number(value, low: int, high: int, spare: int) -> int:
    return min(high, max(low, round(value))) if isinstance(value, (int, float)) else spare


def tidy(brand: Brand) -> Brand:
    """Acerta o que veio estranho; o @ ganha o arroba."""
    handle = " ".join(str(brand.handle).split())[:40]
    if handle and " " not in handle and "/" not in handle and "." not in handle[:1] and not handle.startswith("@"):
        handle = "@" + handle
    colors = tuple(brand.colors) if isinstance(brand.colors, (list, tuple)) and len(brand.colors) == 3 else COLORS
    return replace(brand, handle="" if handle == "@" else handle, footer=" ".join(str(brand.footer).split())[:60],
                   colors=tuple(_hex(color, spare) for color, spare in zip(colors, COLORS)),
                   corner=brand.corner if brand.corner in CORNERS else "baixo_direita",
                   size=_number(brand.size, 5, 60, 18), fade=_number(brand.fade, 0, 80, 0), no_white=bool(brand.no_white))


def load(root) -> Brand | None:
    folder = folder_of(root)
    try:
        saved = json.loads((folder / "marca.json").read_text(encoding="utf-8"))
        brand = Brand(**{name: saved[name] for name in Brand.__dataclass_fields__ if name in saved})
        logo = folder / Path(brand.logo).name if brand.logo else None
        return tidy(replace(brand, logo=str(logo) if logo and logo.is_file() else "", font=str(brand.font)))
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def _write(path: Path, data: bytes) -> None:
    """Grava ao lado e troca de uma vez: nunca fica arquivo pela metade."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, spare = tempfile.mkstemp(dir=path.parent, suffix=".novo")
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
        os.replace(spare, path)
    finally:
        Path(spare).unlink(missing_ok=True)


def _keep_picture(folder: Path, kind: str, image: Image.Image) -> Path:
    """O nome vem do conteúdo: mudar a marca não altera fotos que já usam a peça antiga."""
    out = io.BytesIO()
    image.save(out, "PNG")
    data = out.getvalue()
    path = folder / f"{kind}-{hashlib.sha1(data).hexdigest()[:12]}.png"
    if not path.is_file():
        _write(path, data)
    return path


def read_logo(path) -> Image.Image:
    """A imagem do logo, com no máximo 1000 pontos e sem a sobra transparente em volta."""
    with Image.open(path) as opened:
        opened.draft("RGB", (LOGO_EDGE, LOGO_EDGE))
        image = ImageOps.exif_transpose(opened).convert("RGBA")
    image.thumbnail((LOGO_EDGE, LOGO_EDGE), Image.Resampling.LANCZOS, reducing_gap=3)
    return _trim(image)


def _trim(image: Image.Image) -> Image.Image:
    box = image.getchannel("A").point(lambda value: 255 if value > 8 else 0).getbbox()
    if not box:
        raise ValueError("A imagem do logo está vazia.")
    return image.crop(box)


def save(root, brand: Brand) -> Brand:
    """Guarda a marca (o logo é copiado em PNG) e devolve como ficou."""
    folder, brand = folder_of(root), tidy(brand)
    logo = ""
    if brand.logo:
        source = Path(brand.logo)
        # o que já está guardado não é refeito
        logo = source.name if source.parent == folder else _keep_picture(folder, "logo", read_logo(source)).name
    record = {**asdict(brand), "logo": logo, "colors": list(brand.colors)}
    _write(folder / "marca.json", json.dumps(record, ensure_ascii=False, indent=1).encode("utf-8"))
    return replace(brand, logo=str(folder / logo) if logo else "")


def clear(root) -> None:
    """Esquece a marca. As imagens ficam na pasta: fotos em edição podem estar usando."""
    (folder_of(root) / "marca.json").unlink(missing_ok=True)


def palette(brand: Brand) -> tuple[str, str, str]:
    """(fundo, letra, destaque), no formato das cores dos modelos."""
    return tuple(brand.colors)


# -- desenho das peças ------------------------------------------------------
def border_color(image: Image.Image) -> tuple[int, int, int] | None:
    """A cor clara que domina a beirada do logo; None quando a beirada não é branca."""
    points = np.asarray(image.convert("RGBA"))
    edge = np.concatenate((points[0], points[-1], points[:, 0], points[:, -1]))
    edge = edge[edge[:, 3] > 200]
    if len(edge) < 8:
        return None
    color = np.median(edge[:, :3], axis=0)
    return tuple(int(value) for value in color) if color.min() >= 200 else None


def _spread(reach: np.ndarray, open_: np.ndarray) -> np.ndarray:
    """Cada trecho seguido de pontos abertos, na linha, é alcançado inteiro se um deles for."""
    starts = open_ & ~np.concatenate((np.zeros((len(open_), 1), bool), open_[:, :-1]), axis=1)
    runs = np.where(open_, np.cumsum(starts.ravel()).reshape(open_.shape), 0)
    hit = np.zeros(int(runs.max()) + 1, bool)
    hit[runs[reach]] = True
    hit[0] = False
    return hit[runs]


def without_white(image: Image.Image) -> Image.Image:
    """Tira o fundo branco ligado à beirada. O branco de dentro do desenho fica."""
    color = border_color(image)
    if color is None:
        return image
    points = np.asarray(image.convert("RGBA"))
    open_ = (np.abs(points[..., :3].astype(np.int16) - color).max(axis=2) <= 34) | (points[..., 3] < 16)
    reach = np.zeros_like(open_)
    reach[[0, -1]], reach[:, [0, -1]] = open_[[0, -1]], open_[:, [0, -1]]
    count = -1
    while int(reach.sum()) != count:
        count = int(reach.sum())
        reach = _spread(reach, open_)
        reach = _spread(reach.T, open_.T).T
    keep = Image.fromarray(np.where(reach, 0, 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(.8))
    made = image.convert("RGBA")
    alpha = np.minimum(points[..., 3], np.asarray(keep))
    made.putalpha(Image.fromarray(np.where(reach, 0, alpha).astype(np.uint8)))
    try:
        return _trim(made)
    except ValueError:  # era tudo branco: melhor deixar como estava
        return image


def colors_of(logo: Image.Image) -> tuple[str, str, str]:
    """(fundo, letra, destaque) tiradas do logo."""
    small = logo.convert("RGBA")
    small.thumbnail((120, 120))
    points = np.asarray(small).reshape(-1, 4)
    points = points[points[:, 3] > 200, :3]
    if not len(points):
        return COLORS
    strip = Image.fromarray(points.reshape(1, -1, 3)).quantize(8, method=Image.Quantize.MEDIANCUT)
    table, used = strip.getpalette(), strip.histogram()[:8]
    found = [(count / len(points), tuple(table[index * 3:index * 3 + 3])) for index, count in enumerate(used) if count > len(points) * .02]
    if not found:
        return COLORS
    bright = lambda color: (.2126 * color[0] + .7152 * color[1] + .0722 * color[2]) / 255
    strong = lambda color: (max(color) - min(color)) / 255
    name = lambda color: "#%02x%02x%02x" % tuple(color)
    mix = lambda one, two, part: tuple(round(a + (b - a) * part) for a, b in zip(one, two))
    accent = max(found, key=lambda item: strong(item[1]) * (item[0] + .15))[1]
    if strong(accent) < .2:  # logo preto e branco
        return "#ffffff", "#111111", "#555555"
    dark = [item for item in found if bright(item[1]) < .25]
    back = max(dark)[1] if dark else mix(accent, (0, 0, 0), .82)
    ink = mix(accent, (255, 255, 255), .93)
    return name(back), name(ink), name(accent)


def font_path(root, name: str) -> Path:
    mine = Path(root) / "Filtros" / "Letras"
    if mine not in reels_fonts.folders:
        reels_fonts.folders.insert(0, mine)
    return (name and reels_fonts.find(name)) or SPARE_FONT


def _light(color: str) -> float:
    red, green, blue = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    return (.2126 * red + .7152 * green + .0722 * blue) / 255


def words_picture(root, brand: Brand) -> Image.Image | None:
    """O @ (e o rodapé embaixo) em fundo transparente, com contorno e sombra para ler em qualquer foto."""
    # emojis e símbolos virariam quadradinhos na letra escolhida
    lines = [clean for text in (brand.handle, brand.footer) if (clean := "".join(c for c in text if ord(c) < 0x2190).strip())]
    if not lines:
        return None
    back, ink = brand.colors[0], brand.colors[1]
    edge = back if abs(_light(back) - _light(ink)) > .4 else ("#000000" if _light(ink) > .5 else "#ffffff")
    path = font_path(root, brand.font)
    faces = []
    for number, _line in enumerate(lines):
        size = HANDLE_PX if number == 0 else round(HANDLE_PX * .62)
        try:
            faces.append(ImageFont.truetype(str(path), size))
        except OSError:
            faces.append(ImageFont.truetype(str(SPARE_FONT), size))
    stroke = [max(2, round(face.size * .07)) for face in faces]
    boxes = [face.getbbox(line, stroke_width=width) for line, face, width in zip(lines, faces, stroke)]
    pad, gap = round(HANDLE_PX * .2), round(HANDLE_PX * .12)
    wide = max(box[2] - box[0] for box in boxes) + 2 * pad
    high = sum(box[3] - box[1] for box in boxes) + gap * (len(lines) - 1) + 2 * pad
    words = Image.new("RGBA", (wide, high), (0, 0, 0, 0))
    draw, top = ImageDraw.Draw(words), pad
    for line, face, width, box in zip(lines, faces, stroke, boxes):
        if "esquerda" in brand.corner:
            left = pad
        elif "direita" in brand.corner:
            left = wide - pad - (box[2] - box[0])
        else:
            left = (wide - (box[2] - box[0])) // 2
        draw.text((left - box[0], top - box[1]), line, font=face, fill=ink, stroke_width=width, stroke_fill=edge)
        top += box[3] - box[1] + gap
    shade = Image.new("RGBA", words.size, (0, 0, 0, 0))
    dark = words.getchannel("A").filter(ImageFilter.GaussianBlur(HANDLE_PX * .06)).point(lambda value: round(value * .55))
    shade.paste((0, 0, 0, 255), (0, round(HANDLE_PX * .05)), dark)
    shade.alpha_composite(words)
    return _trim(shade)


@lru_cache(maxsize=4)
def _logo(path: str, stamp: int, no_white: bool) -> Image.Image:
    image = read_logo(path)
    return without_white(image) if no_white else image


def logo_picture(brand: Brand) -> Image.Image | None:
    if not brand.logo:
        return None
    try:
        return _logo(brand.logo, os.stat(brand.logo).st_mtime_ns, brand.no_white)
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return None


def _faded(image: Image.Image, fade: int) -> Image.Image:
    if not fade:
        return image
    made = image.copy()
    made.putalpha(image.getchannel("A").point(lambda value: round(value * (100 - fade) / 100)))
    return made


def pieces(root, brand: Brand, size: tuple[int, int]) -> list[tuple[str, Image.Image, int, float, float]]:
    """Peças já no lugar, para uma imagem deste tamanho: (tipo, imagem, tamanho, x, y), como em ``Sticker``."""
    brand = tidy(brand)
    width, height = size
    short = min(size)
    made = []  # (tipo, imagem, tamanho em % do lado menor, largura e altura na tela)

    def add(kind: str, image: Image.Image, percent: float) -> None:
        percent = min(95, max(5, round(percent)))
        side = max(12, round(short * percent / 100))
        high = side * image.height / image.width
        if high > side * 3:  # logo muito alto: a figurinha limita a altura
            made.append((kind, image, percent, side * 3 * image.width / image.height, side * 3))
        else:
            made.append((kind, image, percent, side, high))

    logo = logo_picture(brand)
    if logo is not None:
        add("logo", _faded(logo, brand.fade), min(brand.size, brand.size * 1.6 * logo.width / logo.height))
    words = words_picture(root, brand)
    if words is not None:
        line = brand.size * (.44 if brand.handle and brand.footer else .28)  # altura, em % do lado menor
        add("arroba", _faded(words, brand.fade), min(90, line * words.width / words.height))
    tall = height > width * 1.6  # vídeo em pé: os botões das redes cobrem as pontas
    side = .045 * width
    top, bottom = (.09 * height, .20 * height) if tall else (.045 * short, .045 * short)
    low, gap = brand.corner.startswith("baixo"), .012 * short
    edge = height - bottom if low else top
    found = []
    for kind, image, percent, wide, high in (reversed(made) if low else made):  # o @ fica na ponta de baixo
        if "esquerda" in brand.corner:
            x = side + wide / 2
        elif "direita" in brand.corner:
            x = width - side - wide / 2
        else:
            x = width / 2
        y = edge - high / 2 if low else edge + high / 2
        edge = edge - high - gap if low else edge + high + gap
        found.append((kind, image, percent, x / width, y / height))
    return found[::-1] if low else found


def stickers(root, brand: Brand | None, size: tuple[int, int], *, start: float = 0.0, end: float = 1e9) -> list[Sticker]:
    """O logo e o @ como figurinhas "imagem" no canto escolhido. ``size`` é (largura, altura) da foto ou do vídeo."""
    if brand is None:
        return []
    folder = folder_of(root)
    return [Sticker(kind="imagem", content=str(_keep_picture(folder, f"peca-{kind}", image)), size=percent, x=x, y=y, start=start, end=end)
            for kind, image, percent, x, y in pieces(root, brand, size)]
