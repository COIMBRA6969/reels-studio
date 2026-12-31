"""Edição de foto: filtros, ajustes, pontos de luz, corte, fundo e texto. Só motor, sem janela.

Toda a cor (filtro + ajustes) vira uma única tabela 3D aplicada pelo Pillow, por isso a prévia é
imediata e a foto grande sai igual ao que se vê. Os filtros são receitas próprias, no espírito dos
conhecidos do Instagram; nada é copiado dele. A foto original nunca é alterada.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from functools import lru_cache
import math
import os
import re
from pathlib import Path
import tempfile

# O NumPy reserva uns 30 MB por núcleo do processador ao abrir; as contas daqui não usam isso.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
import numpy as np  # noqa: E402
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

import reels_emoji
from reels_formats import POSTS
from reels_stickers import put

LUMA = np.array([0.2126, 0.7152, 0.0722])
GRID = 33
RATIOS = {"original": None, "9:16": 9 / 16, "4:5": 4 / 5, "1:1": 1.0, "16:9": 16 / 9}


def ratio_of(name: str) -> float | None:
    """Largura dividida pela altura: de uma chave de RATIOS ou de um formato de postagem."""
    return RATIOS[name] if name in RATIOS else POSTS[name].ratio


# contraste, saturação, calor (azul-amarelo), matiz (verde-rosa), claridade: -1 a 1.
# desbotar: levanta o preto. sombra/luz: (cor, força) pintada nos escuros e nos claros. pb: preto e branco.
FILTERS = {
    "Original": {},
    "Vivo": dict(like="Clarendon", contrast=.22, saturation=.28, shade=((.10, .32, .48), .10), light=((1, .98, .92), .06)),
    "Dourado": dict(like="Juno", contrast=.10, saturation=.16, warmth=.16, light=((1, .90, .62), .12)),
    "Suave": dict(like="Gingham", contrast=-.16, saturation=-.22, fade=.07, brightness=.05, light=((.90, .90, 1), .10)),
    "Claro": dict(like="Lark", contrast=.05, saturation=.08, brightness=.13, warmth=-.04),
    "Pêssego": dict(like="Aden", contrast=-.10, saturation=-.08, brightness=.05, warmth=.10, tint=.07, fade=.05),
    "Praia": dict(like="Valencia", contrast=.06, saturation=.06, warmth=.20, fade=.05, shade=((.30, .10, .20), .10)),
    "Frio": dict(like="Hudson", contrast=.12, saturation=-.04, warmth=-.20, brightness=.05, shade=((.08, .16, .36), .12)),
    "Rosado": dict(like="Nashville", contrast=.04, brightness=.06, warmth=.06, tint=.12, fade=.06,
                   shade=((.16, .20, .52), .12), light=((1, .84, .78), .12)),
    "Retrô": dict(like="1977", contrast=-.04, saturation=.02, warmth=.12, tint=.10, fade=.11, light=((1, .80, .70), .12)),
    "Filme": dict(like="Reyes", contrast=-.08, saturation=-.24, warmth=.09, fade=.12, brightness=.05),
    "Cinema": dict(like="azul e laranja", contrast=.18, saturation=.05, shade=((.02, .30, .38), .26), light=((1, .78, .54), .18)),
    "Noite": dict(like="X-Pro II", contrast=.30, saturation=.10, warmth=.08, brightness=-.05,
                  shade=((.05, .08, .28), .20), light=((1, .92, .66), .12), vignette=.42),
    "Dramático": dict(like="Lo-Fi", contrast=.40, saturation=.26, warmth=.05, vignette=.30),
    "Sépia": dict(like="foto antiga", pb=True, contrast=.04, fade=.05, shade=((.62, .30, .06), .30), light=((1, .80, .48), .42)),
    "P&B suave": dict(like="Moon", pb=True, contrast=-.02, brightness=.05, fade=.05),
    "P&B forte": dict(like="Inkwell", pb=True, contrast=.36),
}


MINE = Path(__file__).resolve().parent.parent / "Filtros"  # filtros aprendidos de fotos antes/depois
BUILT_IN = tuple(FILTERS)


def in_order() -> list[str]:
    """Nomes na ordem da tela: Original, os da pessoa (o mais novo primeiro) e os que vieram com o programa."""
    return [BUILT_IN[0], *reversed([name for name in FILTERS if name not in BUILT_IN]), *BUILT_IN[1:]]


def load_mine(folder: Path = MINE) -> None:
    """Junta aos filtros prontos os que a pessoa ensinou. Arquivo estragado é ignorado."""
    try:
        files = sorted(folder.glob("*.cube"), key=lambda path: path.stat().st_mtime)
    except OSError:
        return
    for path in files[:60]:
        if path.stem in FILTERS:
            continue
        try:
            lines = [line.split() for line in path.read_text(encoding="ascii").splitlines()]
            if lines[0] != ["LUT_3D_SIZE", str(GRID)]:
                continue
            table = np.array([line for line in lines[1:] if line], dtype=np.float64).reshape(GRID, GRID, GRID, 3)
        except (OSError, ValueError, IndexError):
            continue
        if np.isfinite(table).all():
            FILTERS[path.stem] = dict(like="que você guardou", table=np.clip(table, 0, 1))


@dataclass(frozen=True)
class Light:
    """Ponto de luz redondo. Posição e tamanho são frações da foto inteira, antes de cortar ou girar."""
    x: float
    y: float
    size: float = .22  # raio, fração do lado maior
    power: int = 35  # negativo escurece
    warmth: int = 0
    where: str = "tudo"  # tudo, pessoa ou fundo (estes dois usam o recorte)


# Centro de cada cor no círculo de cores, de 0 a 1.
HUES = {"Vermelho": 0.0, "Laranja": .075, "Amarelo": .155, "Verde": .33, "Azul": .58, "Roxo": .80}


@dataclass(frozen=True)
class Edits:
    """Tudo o que a pessoa mudou. Os ajustes vão de -100 a 100 (ou 0 a 100)."""
    filter: str = "Original"
    strength: int = 100
    brightness: int = 0
    contrast: int = 0
    saturation: int = 0
    warmth: int = 0
    highlights: int = 0
    shadows: int = 0
    sharpness: int = 0
    vignette: int = 0
    fade: int = 0
    exposure: int = 0  # luz geral, como abrir ou fechar a câmera
    tint: int = 0  # verde (-) a rosa (+)
    haze: int = 0  # tirar névoa
    clarity: int = 0  # contraste das formas, sem mexer no geral
    noise: int = 0  # tirar ruído
    grain: int = 0
    mix: tuple[tuple[str, int, int, int], ...] = ()  # (cor, tom, força, luz) de cada cor mexida
    lights: tuple["Light", ...] = ()
    ratio: str = "original"
    zoom: int = 0  # 0 = preenche; até 100 = aproxima 3x; negativo = diminui e sobra fundo em volta
    fill: str = "desfocado"  # o que aparece em volta: "desfocado" ou uma cor
    x: float = 0.5  # centro do corte, fração da foto já girada
    y: float = 0.5
    turns: int = 0  # quartos de volta, no sentido do relógio
    flip: bool = False
    angle: float = 0.0  # endireitar, em graus
    lean: int = 0  # perspectiva: prédio caindo para trás (+) ou para a frente (-)
    side: int = 0  # perspectiva de lado
    skin: int = 0  # suavizar a pele
    area: str = "tudo"  # onde as cores pegam: tudo, pessoa ou fundo
    other: "Edits | None" = None  # as cores do outro lado; ``other.area`` diz qual é

    def turn_to(self, area: str) -> "Edits":
        """Passa a mexer em ``area``. Pessoa e fundo guardam cada um as suas cores; em "tudo" valem as que estão na tela."""
        if area == self.area:
            return self
        if area == "tudo":
            return replace(self, area=area)
        across = {"pessoa": "fundo", "fundo": "pessoa"}[area]
        if self.other is not None and self.other.area == area:
            return replace(self, **self.other.tones(), area=area, other=Edits(**self.tones(), area=across))
        if self.area == "tudo":
            return replace(self, area=area)
        return replace(self, **Edits().tones(), area=area, other=Edits(**self.tones(), area=across))

    def tones(self) -> dict:
        return {name: getattr(self, name) for name in TONES}

    def plain_frame(self) -> bool:
        return (self.ratio, self.zoom, self.turns, self.flip, self.angle, self.lean, self.side) == ("original", 0, 0, False, 0.0, 0, 0)


TONES = ("filter", "strength", "brightness", "contrast", "saturation", "warmth", "highlights", "shadows", "sharpness", "vignette", "fade", "exposure",
         "tint", "haze", "clarity", "noise", "grain", "mix", "skin")


# ---------------------------------------------------------------- cor
def _tone(rgb, *, contrast=0.0, brightness=0.0, saturation=0.0, warmth=0.0, tint=0.0, fade=0.0, highlights=0.0,
          shadows=0.0, haze=0.0, shade=None, light=None, pb=False, mix=(), **_other):
    """Aplica uma receita a cores de 0 a 1 (última dimensão = R, G, B)."""
    if haze:
        veil = .45 * haze
        rgb = np.clip((rgb - veil * (1 - .35 * rgb)) / (1 - veil * .65), 0, 1)
    if mix:
        rgb = _mix(np.clip(rgb, 0, 1), mix)
    if pb:
        rgb = np.repeat((rgb @ LUMA)[..., None], 3, axis=-1)
    if brightness:
        rgb = np.clip(rgb, 0, 1) ** (2.0 ** (-1.15 * brightness))  # clareia o meio sem estourar branco nem preto
    if warmth or tint:
        gray = rgb @ LUMA
        rgb = rgb * np.array([1 + .30 * warmth + .10 * tint, 1 + .04 * warmth - .16 * tint, 1 - .36 * warmth + .10 * tint])
        rgb = rgb * (gray / np.maximum(rgb @ LUMA, 1e-4))[..., None]  # muda a cor, não a luz
    if shadows or highlights:
        level = np.clip(rgb @ LUMA, 0, 1)
        moved = level + .55 * shadows * level * (1 - level) ** 3 * 2.4 + .55 * highlights * level ** 3 * (1 - level) * 2.4
        rgb = rgb * (np.clip(moved, 0, 1) / np.maximum(level, 1e-4))[..., None]
    if contrast:
        rgb = np.clip(rgb, 0, 1)
        if contrast > 0:  # curva em S: não corta as pontas
            curve = rgb * rgb * (3 - 2 * rgb)
            rgb = rgb + min(1.0, contrast * 1.25) * (curve - rgb)
        else:
            rgb = .5 + (rgb - .5) * (1 + .6 * contrast)
    if saturation:
        gray = (rgb @ LUMA)[..., None]
        if saturation > 0:  # cor já forte sobe menos, para a pele não ficar laranja
            spread = rgb.max(-1, keepdims=True) - rgb.min(-1, keepdims=True)
            rgb = gray + (rgb - gray) * (1 + saturation * (1.35 - .8 * np.clip(spread, 0, 1)))
        else:
            rgb = gray + (rgb - gray) * (1 + saturation)
    level = np.clip(rgb @ LUMA, 0, 1)[..., None]
    if shade:
        color, power = np.array(shade[0]), shade[1]
        rgb = rgb + power * (1 - level) ** 1.5 * (color - color @ LUMA + .5 * (color @ LUMA) * (1 - level))
    if light:
        color, power = np.array(light[0]), light[1]
        rgb = rgb + power * level ** 1.5 * (color - color @ LUMA)
    if fade:
        rgb = fade + rgb * (1 - 1.25 * fade)
    return np.clip(rgb, 0, 1)


def _mix(rgb, mix, hues=HUES):
    """Muda uma cor de cada vez, com passagem suave para as vizinhas e sem tocar nos cinzas."""
    top, bottom = rgb.max(-1), rgb.min(-1)
    spread = top - bottom
    safe = np.maximum(spread, 1e-6)
    red, green, blue = np.moveaxis(rgb, -1, 0)
    hue = np.where(top == red, ((green - blue) / safe) % 6, np.where(top == green, (blue - red) / safe + 2,
                                                                     (red - green) / safe + 4)) / 6
    middle, strong = (top + bottom) / 2, spread
    turn, more, bright = np.zeros_like(hue), np.zeros_like(hue), np.zeros_like(hue)
    centres = sorted(hues.values())
    for name, tone, force, light in mix:
        centre = hues[name]
        at = centres.index(centre)
        before, after = (centre - centres[at - 1]) % 1, (centres[(at + 1) % len(centres)] - centre) % 1
        away = (hue - centre + .5) % 1 - .5
        near = np.clip(1 - np.where(away < 0, -away / before, away / after), 0, 1)
        near = near * near * (3 - 2 * near)
        turn, more, bright = turn + near * tone, more + near * force, bright + near * light
    vivid = np.clip(strong * 4, 0, 1)
    hue = (hue + vivid * turn / 100 * .09) % 1
    strong = strong * np.clip(1 + more / 100, 0, 2.2)
    middle = np.clip(middle + vivid * bright / 100 * .28 * np.sqrt(np.clip(spread, 0, 1)), 0, 1)
    strong = np.minimum(strong, 2 * np.minimum(middle, 1 - middle))
    wheel = np.stack([np.clip(np.abs((hue * 6 + shift) % 6 - 3) - 1, 0, 1)
                      for shift in (0, 4, 2)], -1)
    return middle[..., None] + (wheel - .5) * strong[..., None]


def _look_up(table, colors):
    """Lê a tabela de um filtro ensinado em cores quaisquer, misturando os oito pontos vizinhos."""
    place = np.clip(colors, 0, 1) * (GRID - 1)
    low = np.minimum(place.astype(int), GRID - 2)
    part = place - low
    made = np.zeros_like(colors)
    for corner in range(8):
        step = [corner >> bit & 1 for bit in range(3)]
        weight = np.prod([part[..., n] if step[n] else 1 - part[..., n] for n in range(3)], axis=0)
        made += weight[..., None] * table[low[..., 2] + step[2], low[..., 1] + step[1], low[..., 0] + step[0]]
    return made


@lru_cache(maxsize=48)
def _table(name: str, strength: int, brightness: int = 0, contrast: int = 0, saturation: int = 0, warmth: int = 0,
           highlights: int = 0, shadows: int = 0, fade: int = 0, tint: int = 0, haze: int = 0, mix: tuple = (), exposure: int = 0):
    axis = np.linspace(0, 1, GRID)
    blue, green, red = np.meshgrid(axis, axis, axis, indexing="ij")
    start = np.stack((red, green, blue), axis=-1)
    if exposure:
        gain = 2.0 ** (abs(exposure) / 100 * 1.7)
        start = 1 - (1 - start) ** gain if exposure > 0 else start * (1 - (1 - 1 / gain) * (1 - .5 * start))
    colors = start
    recipe = FILTERS[name]
    if recipe and strength:
        changed = _look_up(recipe["table"], start) if "table" in recipe else _tone(start, **recipe)
        colors = start + (changed - start) * (strength / 100)
    colors = _tone(colors, brightness=brightness / 100, contrast=contrast / 100, saturation=saturation / 100,
                   warmth=warmth / 100, highlights=highlights / 100, shadows=shadows / 100, fade=.25 * fade / 100,
                   tint=tint / 100 * .6, haze=haze / 100, mix=mix)
    return ImageFilter.Color3DLUT(GRID, colors.astype(np.float32).ravel(), channels=3, target_mode="RGB", _copy_table=False)


def _vignette(size: tuple[int, int], power: float) -> Image.Image:
    """Máscara que escurece os cantos; feita pequena e ampliada, para foto grande não pesar."""
    width, height = 160, max(8, round(160 * size[1] / size[0]))
    y, x = np.ogrid[-1:1:height * 1j, -1:1:width * 1j]
    far = np.clip((np.sqrt(x * x + y * y) - .45) / .97, 0, 1)
    mask = 255 * power * .85 * far * far * (3 - 2 * far)
    return Image.fromarray(mask.astype(np.uint8), "L").resize(size, Image.Resampling.BICUBIC)


def color(image: Image.Image, edits: Edits, *, scale: float = 1.0) -> Image.Image:
    """Cor, nitidez e cantos. `scale` é o tamanho desta imagem em relação à foto final."""
    key = (edits.filter, edits.strength, edits.brightness, edits.contrast, edits.saturation, edits.warmth,
           edits.highlights, edits.shadows, edits.fade, edits.tint, edits.haze, edits.mix, edits.exposure)
    if edits.noise:
        image = _smooth(image, edits.noise / 100)
    if edits.filter == "Original":
        key = (key[0], 100, *key[2:])
    if key != ("Original", 100) + (0,) * 9 + ((), 0):
        image = image.filter(_table(*key))
    if edits.skin:
        image = _soft(image, edits.skin / 100)
    if edits.clarity:
        image = _clear(image, edits.clarity / 100)
    if edits.sharpness:
        radius = max(.6, max(image.size) / 1100)
        image = image.filter(ImageFilter.UnsharpMask(radius=radius, percent=round(1.6 * edits.sharpness), threshold=2))
    corner = min(1.0, edits.vignette / 100 + FILTERS[edits.filter].get("vignette", 0) * edits.strength / 100)
    if corner > 0:
        image = Image.composite(Image.new("RGB", image.size), image, _vignette(image.size, corner))
    return _grain(image, edits.grain / 100) if edits.grain else image


def _box(values, radius: int):
    """Média numa janela quadrada; custo igual para qualquer raio."""
    for axis in (0, 1):
        size = values.shape[axis]
        reach = min(radius, max(1, (size - 1) // 2))
        total = np.cumsum(np.pad(values, [(reach + 1, reach) if n == axis else (0, 0) for n in range(2)], mode="edge"),
                          axis=axis, dtype=np.float64)
        step = 2 * reach + 1
        upper = np.take(total, range(step, size + step), axis=axis)
        values = ((upper - np.take(total, range(size), axis=axis)) / step).astype(np.float32)
    return values


def _clear(image: Image.Image, power: float) -> Image.Image:
    """Clareza: realça as formas nos tons médios, sem criar halo forte."""
    pixels = np.asarray(image, dtype=np.float32) / 255
    level = pixels @ LUMA.astype(np.float32)
    small = Image.fromarray(level).resize((max(8, image.width // 4), max(8, image.height // 4)), Image.Resampling.BOX)
    around = _box(_box(np.asarray(small), max(2, max(small.size) // 45)), max(2, max(small.size) // 45))
    around = np.asarray(Image.fromarray(around).resize(image.size, Image.Resampling.BICUBIC))
    change = np.clip(level - around, -.16, .16) * power * .9 * (4 * level * (1 - level))
    ratio = np.clip(level + change, 0, 1) / np.maximum(level, 1e-3)
    return Image.fromarray((np.clip(pixels * ratio[..., None], 0, 1) * 255 + .5).astype(np.uint8))


def _smooth(image: Image.Image, power: float) -> Image.Image:
    """Tira o granulado mantendo as bordas (filtro guiado); a cor é alisada mais que a luz."""
    parts = [np.asarray(part, dtype=np.float32) / 255 for part in image.convert("YCbCr").split()]
    guide, radius = parts[0], max(2, round(max(image.size) / 500))
    middle = _box(guide, radius)
    spread = np.maximum(_box(guide * guide, radius) - middle * middle, 0)
    result = []
    for index, part in enumerate(parts):
        limit = (.0022 if index == 0 else .012) * power * power + 1e-6
        average = middle if index == 0 else _box(part, radius)
        slope = (spread if index == 0 else _box(guide * part, radius) - middle * average) / (spread + limit)
        result.append(_box(slope, radius) * guide + _box(average - slope * middle, radius))
    pieces = [Image.fromarray((np.clip(part, 0, 1) * 255 + .5).astype(np.uint8)) for part in result]
    return Image.merge("YCbCr", pieces).convert("RGB")


def _soft(image: Image.Image, power: float) -> Image.Image:
    """Suaviza só o que tem cor de pele. Olho, cabelo e contorno são bordas fortes e ficam; um pouco da textura também."""
    light, blue, red = (np.asarray(part, dtype=np.float32) for part in image.convert("YCbCr").split())
    fall = lambda value, low, high: np.clip(np.minimum(value - low, high - value) / 7, 0, 1)
    where = fall(blue, 76, 130) * fall(red, 132, 178) * np.clip((light - 35) / 30, 0, 1)
    where = _box(where, max(1, max(image.size) // 400))
    radius = max(2, round(max(image.size) / 130))
    middle = _box(light, radius)
    spread = np.maximum(_box(light * light, radius) - middle * middle, 0)
    slope = spread / (spread + 260)
    calm = _box(slope, radius) * light + _box(middle * (1 - slope), radius)
    change = (calm - light) * where * min(1.0, power) * .8
    pixels = np.asarray(image, dtype=np.float32) + change[..., None]
    return Image.fromarray((np.clip(pixels, 0, 255) + .5).astype(np.uint8))


def _grain(image: Image.Image, power: float) -> Image.Image:
    """Granulado de filme, sempre o mesmo desenho, do mesmo tamanho na prévia e na foto grande."""
    width = 1100
    size = (width, max(8, round(width * image.height / image.width)))
    noise = np.random.default_rng(7).normal(0, 1, (size[1], size[0])).astype(np.float32)
    noise = np.asarray(Image.fromarray(noise).resize(image.size, Image.Resampling.BICUBIC))
    pixels = np.asarray(image, dtype=np.float32) / 255
    level = pixels @ LUMA.astype(np.float32)
    pixels = pixels + (noise * power * .075 * (.35 + 2.6 * level * (1 - level)))[..., None]
    return Image.fromarray((np.clip(pixels, 0, 1) * 255 + .5).astype(np.uint8))


# ---------------------------------------------------------------- pontos de luz
def shine(image: Image.Image, lights: tuple[Light, ...], alpha: Image.Image | None = None) -> Image.Image:
    """Clareia ou escurece em volta de cada ponto. Usa a foto inteira, antes do corte."""
    if not lights:
        return image
    clear = image.getchannel("A") if image.mode == "RGBA" else None
    pixels = np.asarray(image.convert("RGB"), dtype=np.float32) / 255
    height, width = pixels.shape[:2]
    # As máscaras são suaves: calculadas pequenas e ampliadas, pesam pouco.
    small = max(8, round(width * min(1, 480 / max(image.size)))), max(8, round(height * min(1, 480 / max(image.size))))
    rows, columns = np.mgrid[0:small[1], 0:small[0]].astype(np.float32)
    person = None
    stops, warm = np.zeros((height, width), np.float32), np.zeros((height, width), np.float32)
    grow = lambda value: np.asarray(Image.fromarray(value).resize((width, height), Image.Resampling.BICUBIC))
    for light in lights:
        reach = max(.01, light.size) * max(small)
        away = np.hypot(columns - light.x * small[0], rows - light.y * small[1]) / reach
        mask = grow(np.exp(-1.9 * away ** 2.2).astype(np.float32))
        if light.where != "tudo" and alpha is not None:
            if person is None:
                person = np.asarray(alpha.filter(ImageFilter.GaussianBlur(max(image.size) / 700)), dtype=np.float32) / 255
            mask = mask * (person if light.where == "pessoa" else 1 - person)
        stops += mask * light.power / 100 * 1.7
        warm += mask * light.warmth / 100
    level = pixels @ LUMA.astype(np.float32)
    gain = np.exp2(stops)
    wanted = level * gain / (1 + level * (gain - 1))  # sobe sem estourar o branco nem fechar o preto
    ratio = (wanted / np.maximum(level, 1e-3))[..., None]
    even = pixels * gain[..., None] / (1 + pixels * (gain[..., None] - 1))
    pixels = .55 * np.clip(pixels * ratio, 0, 1) + .45 * even
    if warm.any():
        pixels = pixels * (1 + warm[..., None] * np.float32([.16, .02, -.24]))
    made = Image.fromarray((np.clip(pixels, 0, 1) * 255 + .5).astype(np.uint8))
    if clear is not None:
        made.putalpha(clear)
    return made


# ---------------------------------------------------------------- enquadramento
def turned(image: Image.Image, edits: Edits) -> Image.Image:
    if edits.turns % 4:
        image = image.transpose({1: Image.Transpose.ROTATE_270, 2: Image.Transpose.ROTATE_180,
                                 3: Image.Transpose.ROTATE_90}[edits.turns % 4])
    image = ImageOps.mirror(image) if edits.flip else image
    return _upright(image, edits.lean / 100, edits.side / 100) if edits.lean or edits.side else image


def _upright(image: Image.Image, lean: float, side: float) -> Image.Image:
    """Corrige a perspectiva. Estica de dentro para fora: o tamanho não muda e não sobra canto vazio."""
    width, height = image.size
    top, bottom = .3 * max(lean, 0) * width, .3 * max(-lean, 0) * width
    left, right = .3 * max(side, 0) * height, .3 * max(-side, 0) * height
    source = ((top, left), (width - top, right), (width - bottom, height - right), (bottom, height - left))
    rows, wanted = [], []
    for (u, v), (x, y) in zip(((0, 0), (width, 0), (width, height), (0, height)), source):
        rows += [[u, v, 1, 0, 0, 0, -x * u, -x * v], [0, 0, 0, u, v, 1, -y * u, -y * v]]
        wanted += [x, y]
    return image.transform(image.size, Image.Transform.PERSPECTIVE, np.linalg.solve(np.array(rows, float), np.array(wanted, float)).tolist(),
                           resample=Image.Resampling.BICUBIC)


def crop_size(width: int, height: int, edits: Edits) -> tuple[float, float]:
    """Tamanho do corte em pixels da foto já virada, sem nunca mostrar borda vazia."""
    ratio = ratio_of(edits.ratio) or width / height
    wide, tall = (width, width / ratio) if width / height <= ratio else (height * ratio, height)
    turn = math.radians(abs(edits.angle))
    cos, sin = math.cos(turn), math.sin(turn)
    fit = min(1.0, width / (wide * cos + tall * sin), height / (wide * sin + tall * cos))
    if edits.zoom >= 0:
        fit /= 3 ** (edits.zoom / 100)
        return wide * fit, tall * fit
    whole = max((width * cos + height * sin) / (wide * fit), (width * sin + height * cos) / (tall * fit))
    bigger = (2 * whole) ** (-edits.zoom / 100)
    if abs(bigger / whole - 1) < .012:  # encaixa certinho quando a foto cabe inteira
        bigger = whole
    return wide * fit * bigger, tall * fit * bigger


def whole_zoom(width: int, height: int, edits: Edits) -> int:
    """O zoom em que a foto cabe inteira no formato (0 quando ela já cabe). Medidas da foto original."""
    if edits.turns % 2:
        width, height = height, width
    wide, tall = crop_size(width, height, replace(edits, zoom=0))
    turn = math.radians(abs(edits.angle))
    whole = max((width * math.cos(turn) + height * math.sin(turn)) / wide, (width * math.sin(turn) + height * math.cos(turn)) / tall)
    return 0 if whole < 1.005 else -round(100 * math.log(whole) / math.log(2 * whole))


def resized(edits: Edits, width: int, height: int, times: float) -> Edits:
    """A foto ``times`` vezes maior dentro do quadro, com o meio dela parado. Medidas da foto original."""
    if edits.turns % 2:
        width, height = height, width
    now, full = (crop_size(width, height, item)[0] for item in (edits, replace(edits, zoom=0)))
    wanted = now / max(.01, times)
    if wanted <= full:
        zoom = round(100 * math.log(full / wanted) / math.log(3))
    else:
        most = crop_size(width, height, replace(edits, zoom=-100))[0]
        zoom = -round(100 * math.log(wanted / full) / math.log(most / full))
    made = replace(edits, zoom=min(100, max(-100, zoom)))
    grown = crop_size(width, height, made)[0] / now
    return replace(made, x=.5 - (.5 - edits.x) * grown, y=.5 - (.5 - edits.y) * grown)


def rotated(edits: Edits, degrees: float) -> Edits:
    """Gira qualquer quantidade no sentido do relógio: quartos de volta mais o ângulo que sobra."""
    angle, turns, x, y = edits.angle + degrees, edits.turns, edits.x, edits.y
    while angle > 45:
        angle, turns, x, y = angle - 90, turns + (-1 if edits.flip else 1), 1 - y, x
    while angle < -45:
        angle, turns, x, y = angle + 90, turns + (1 if edits.flip else -1), y, 1 - x
    return replace(edits, angle=0.0 if abs(angle) < 2 else round(angle, 1), turns=turns % 4, x=x, y=y)


def photo_box(edits: Edits, width: int, height: int) -> list[tuple[float, float]]:
    """Os quatro cantos e o meio da foto, em fração do quadro. Pode passar de 0 a 1."""
    if edits.turns % 2:
        width, height = height, width
    wide, tall = crop_size(width, height, edits)
    turn = math.radians(edits.angle)
    cos, sin, found = math.cos(turn), math.sin(turn), []
    for x, y in ((0, 0), (1, 0), (1, 1), (0, 1), (.5, .5)):
        right, down = (x - edits.x) * width, (y - edits.y) * height
        found.append((.5 + (cos * right - sin * down) / wide, .5 + (sin * right + cos * down) / tall))
    return found


def settle(edits: Edits, width: int, height: int) -> Edits:
    """Traz o centro do corte para dentro da foto. Medidas da foto original."""
    if edits.turns % 2:
        width, height = height, width
    wide, tall = crop_size(width, height, edits)
    turn = math.radians(abs(edits.angle))
    half_x = (wide * math.cos(turn) + tall * math.sin(turn)) / 2 / width
    half_y = (wide * math.sin(turn) + tall * math.cos(turn)) / 2 / height
    # Corte maior que a foto: ela anda dentro do quadro, sem sair dele.
    return replace(edits, x=min(max(edits.x, min(half_x, 1 - half_x)), max(half_x, 1 - half_x)),
                   y=min(max(edits.y, min(half_y, 1 - half_y)), max(half_y, 1 - half_y)))


def _inside(image: Image.Image, edits: Edits, wide: float, tall: float, edge: int) -> Image.Image:
    """A foto (já virada) menor que o quadro, com o fundo escolhido no que sobra."""
    scale = min(1.0, max(edge, *image.size) / max(wide, tall))
    size = max(1, round(wide * scale)), max(1, round(tall * scale))
    if edits.fill != "desfocado":
        back = Image.new(image.mode, size, edits.fill)
    elif image.mode == "RGBA":
        back = Image.new("RGBA", size)  # foto sem fundo continua sem fundo
    else:
        tiny = ImageOps.fit(image, (max(8, round(160 * min(1, wide / tall))), max(8, round(160 * min(1, tall / wide)))), Image.Resampling.BOX)
        back = tiny.filter(ImageFilter.GaussianBlur(7)).resize(size, Image.Resampling.BICUBIC).point(lambda value: round(value * .82))
    if scale < 1:
        image = image.resize((max(1, round(image.width * scale)), max(1, round(image.height * scale))), Image.Resampling.LANCZOS)
    centre_x, centre_y = edits.x * image.width, edits.y * image.height
    if edits.angle:
        turn = math.radians(edits.angle)
        cos, sin, middle_x, middle_y = math.cos(turn), math.sin(turn), size[0] / 2, size[1] / 2
        image = image.convert("RGBA").transform(size, Image.Transform.AFFINE, (
            cos, sin, centre_x - cos * middle_x - sin * middle_y,
            -sin, cos, centre_y + sin * middle_x - cos * middle_y), resample=Image.Resampling.BICUBIC)
        spot = (0, 0)
    else:
        spot = round(size[0] / 2 - centre_x), round(size[1] / 2 - centre_y)
    if back.mode == "RGBA":
        layer = Image.new("RGBA", size)
        layer.paste(image, spot)
        return Image.alpha_composite(back, layer)
    back.paste(image, spot, image if image.mode == "RGBA" else None)
    return back


def frame(image: Image.Image, edits: Edits, edge: int = 0) -> Image.Image:
    """``edge``: lado maior mínimo quando a foto fica menor que o quadro."""
    if edits.plain_frame():
        return image
    edits = settle(edits, *image.size)
    image = turned(image, edits)
    width, height = image.size
    wide, tall = crop_size(width, height, edits)
    if edits.zoom < 0:
        return _inside(image, edits, wide, tall, edge)
    size = max(1, round(wide)), max(1, round(tall))
    centre_x, centre_y = edits.x * width, edits.y * height
    if not edits.angle:
        left = min(max(0, round(centre_x - size[0] / 2)), max(0, width - size[0]))
        top = min(max(0, round(centre_y - size[1] / 2)), max(0, height - size[1]))
        return image.crop((left, top, min(width, left + size[0]), min(height, top + size[1])))
    turn = math.radians(edits.angle)
    cos, sin = math.cos(turn), math.sin(turn)
    middle_x, middle_y = size[0] / 2, size[1] / 2
    return image.transform(size, Image.Transform.AFFINE, (
        cos, sin, centre_x - cos * middle_x - sin * middle_y,
        -sin, cos, centre_y + sin * middle_x - cos * middle_y), resample=Image.Resampling.BICUBIC)


@dataclass(frozen=True)
class Text:
    content: str = ""
    x: float = .5  # centro do texto, fração da foto pronta
    y: float = .82
    size: int = 8  # altura da letra, % do lado menor
    font: str = "Arial"
    color: str = "#ffffff"
    look: str = "contorno"  # contorno, caixa ou simples


@dataclass(frozen=True)
class Background:
    """O que fica atrás da pessoa recortada."""
    kind: str = ""  # "" = fundo original; transparente, cor, desfocar ou foto
    color: str = "#ffffff"
    blur: int = 50
    picture: Path | None = None


@dataclass(frozen=True)
class Border:
    """Moldura por dentro da foto: o tamanho da imagem não muda."""
    size: int = 0  # largura, % do lado menor
    color: str = "#ffffff"
    round: int = 0  # cantos redondos, 0 a 100


def edge(image: Image.Image, border: Border) -> Image.Image:
    if not border.size:
        return image
    wide = max(1, round(min(image.size) * border.size / 100))
    inner = (wide, wide, image.width - 1 - wide, image.height - 1 - wide)
    mask = Image.new("L", image.size, 255)
    ImageDraw.Draw(mask).rounded_rectangle(inner, radius=round(min(image.size) * border.round / 400), fill=0)
    if border.round:  # curva lisa
        mask = mask.filter(ImageFilter.GaussianBlur(.7))
    made = image.copy()
    made.paste(Image.new(image.mode, image.size, border.color), (0, 0), mask)
    return made


FONTS = {"Arial": "arialbd.ttf", "Impacto": "impact.ttf", "Georgia": "georgiab.ttf", "Verdana": "verdanab.ttf",
         "Manuscrita": "segoescb.ttf"}


def compose(base: Image.Image, cut: Image.Image | None, background: Background, picture: Image.Image | None = None):
    """Junta a pessoa recortada com o fundo escolhido. Devolve RGB, ou RGBA quando o fundo é transparente."""
    if not background.kind or cut is None:
        return base
    if background.kind == "transparente":
        return cut
    if background.kind == "desfocar":
        # A pessoa sai antes de desfocar, senão a cor dela vaza em volta como um halo.
        size, small = base.size, base.copy()
        small.thumbnail((900, 900))
        gone = ImageOps.invert(cut.getchannel("A").resize(small.size)).filter(ImageFilter.MinFilter(9))
        radius = 2 + max(small.size) * .035 * background.blur / 100
        weight = np.asarray(gone.filter(ImageFilter.GaussianBlur(radius)), dtype=np.float32)[..., None] / 255
        empty = Image.composite(small, Image.new("RGB", small.size), gone).filter(ImageFilter.GaussianBlur(radius))
        plain = np.asarray(small.filter(ImageFilter.GaussianBlur(radius)), dtype=np.float32)
        filled = np.asarray(empty, dtype=np.float32) / np.maximum(weight, .02)
        sure = np.clip(weight * 6, 0, 1)
        behind = Image.fromarray(np.clip(filled * sure + plain * (1 - sure), 0, 255).astype(np.uint8)).resize(
            size, Image.Resampling.BICUBIC)
    elif background.kind == "foto" and picture is not None:
        behind = ImageOps.fit(picture, base.size, Image.Resampling.LANCZOS)
    else:
        behind = Image.new("RGB", base.size, background.color)
    behind.paste(cut, mask=cut.getchannel("A"))
    return behind


def font_file(font: str) -> Path:
    folder = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    if font in FONTS:
        return folder / FONTS[font]
    import reels_fonts
    return reels_fonts.find(font) or folder / "arialbd.ttf"


def _letters(font: str, size: int):
    for path in (font_file(font), font_file("Arial")):
        try:
            return ImageFont.truetype(str(path), size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def _is_emoji(letter: str) -> bool:
    code = ord(letter)
    return code >= 0x1F000 or 0x2600 <= code <= 0x27BF or code in (0xFE0F, 0x200D, 0x2B50, 0x2B55, 0x20E3)


def write_text(image: Image.Image, text: Text) -> Image.Image:
    """Escreve o texto, quebrando a linha para nunca sair da foto."""
    if not text.content.strip():
        return image
    side = min(image.size)
    size = max(8, round(side * text.size / 100))
    font, emoji = _letters(text.font, size), None
    if any(map(_is_emoji, text.content)):
        try:
            emoji = ImageFont.truetype(str(Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "seguiemj.ttf"),
                                       round(size * .86))
        except OSError:
            pass

    def runs(line: str):
        """Separa letras de emojis: (texto, falso), (texto, verdadeiro) na fonte do Windows ou (emoji, desenho)."""
        found: list[list] = []
        if emoji is not None:
            import regex
            for cluster in regex.findall(r"\X", line):
                if any(map(_is_emoji, cluster)) or "\u20e3" in cluster:
                    found.append([cluster, reels_emoji.fit(cluster, round(size * 1.02)) or True])
                elif found and found[-1][1] is False:
                    found[-1][0] += cluster
                else:
                    found.append([cluster, False])
            return found
        for letter in line:
            kind = emoji is not None and _is_emoji(letter)
            if found and found[-1][1] == kind:
                found[-1][0] += letter
            else:
                found.append([letter, kind])
        return found

    def width(line: str) -> float:
        return sum(length(piece, kind) for piece, kind in runs(line))

    def length(piece: str, kind) -> float:
        if isinstance(kind, Image.Image):
            return kind.width + size * .1
        return (emoji if kind else font).getlength(piece)

    room, lines = image.width * .92, []
    for paragraph in text.content.strip().splitlines():
        line = ""
        for word in paragraph.split():
            while width(word) > room and len(word) > 1:  # palavra maior que a foto: parte no meio
                fits = next((n for n in range(len(word) - 1, 0, -1) if width(line + " " * bool(line) + word[:n]) <= room), 0)
                if not fits and line:
                    lines.append(line)
                    line = ""
                    continue
                lines.append(line + " " * bool(line) + word[:max(1, fits)])
                line, word = "", word[max(1, fits):]
            candidate = f"{line} {word}".strip()
            if width(candidate) <= room:
                line = candidate
            else:
                lines.append(line)
                line = word
        lines.append(line)
    step, pad = round(size * 1.22), round(size * .32)
    high, wide = step * len(lines), max(map(width, lines), default=0)
    left = min(max(text.x * image.width, wide / 2 + pad), image.width - wide / 2 - pad)
    top = min(max(text.y * image.height - high / 2, pad), max(pad, image.height - high - pad))
    layer = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    red, green, blue = (int(text.color[i:i + 2], 16) for i in (1, 3, 5))
    dark = .2126 * red + .7152 * green + .0722 * blue < 110
    behind = (255, 255, 255, 255) if dark else (0, 0, 0, 255)
    if text.look == "caixa":
        draw.rounded_rectangle((left - wide / 2 - pad, top - pad * .6, left + wide / 2 + pad, top + high + pad * .6),
                               radius=pad, fill=(*behind[:3], 190))
    border = max(1, round(size * .075)) if text.look == "contorno" else 0
    for index, line in enumerate(lines):
        x, y = left - width(line) / 2, top + index * step + step / 2
        for piece, kind in runs(line):
            if isinstance(kind, Image.Image):
                layer.alpha_composite(kind, (max(0, round(x + size * .05)), max(0, round(y - kind.height / 2))))
            elif kind:
                draw.text((x, y), piece, font=emoji, embedded_color=True, anchor="lm")
            else:
                draw.text((x, y), piece, font=font, fill=(red, green, blue, 255), anchor="lm",
                          stroke_width=border, stroke_fill=behind)
            x += length(piece, kind)
    if image.mode == "RGBA":
        return Image.alpha_composite(image, layer)
    return Image.alpha_composite(image.convert("RGBA"), layer).convert("RGB")


def render(image: Image.Image, edits: Edits, text: Text = Text(), *, exact: bool = False, stickers=(),
           border: Border = Border(), person: Image.Image | None = None) -> Image.Image:
    """A foto editada. Com ``exact``, um formato de postagem sai no tamanho que a rede pede."""
    post = POSTS.get(edits.ratio) if exact else None
    room = max(post.width, post.height) if post else 0
    if edits.area == "tudo" or person is None:
        person = None
    elif person.size == image.size:  # o recorte acompanha o corte da foto
        person = frame(person.convert("RGB"), replace(edits, fill="#000000"), room).convert("L")
    image = frame(image, edits, room)
    if exact and edits.ratio in POSTS:
        post = POSTS[edits.ratio]
        image = image.resize((post.width, post.height), Image.Resampling.LANCZOS)
    if image.mode == "RGBA":
        made = color(image.convert("RGB"), edits)
        made.putalpha(image.getchannel("A"))
    else:
        made = color(image, edits)
    if person is not None:
        person = person.resize(image.size, Image.Resampling.BILINEAR) if person.size != image.size else person
        rest = image
        if edits.other is not None:  # o outro lado também tem as cores dele
            across = replace(edits, **edits.other.tones())
            rest = color(image.convert("RGB"), across)
            if image.mode == "RGBA":
                rest.putalpha(image.getchannel("A"))
        made = Image.composite(made, rest, person if edits.area == "pessoa" else person.point(lambda value: 255 - value))
    return write_text(put(edge(made, border), stickers), text)


def improve(image: Image.Image) -> dict:
    """Ajustes sugeridos para esta foto: luz, contraste, cor e um pouco de nitidez."""
    small = image.copy()
    small.thumbnail((256, 256))
    pixels = np.asarray(small.convert("RGB"), dtype=np.float64) / 255
    level = pixels @ LUMA
    low, middle, high = np.percentile(level, (3, 50, 97))
    spread = float(np.mean(pixels.max(-1) - pixels.min(-1)))
    clip = lambda value, bottom, top: int(round(min(max(value, bottom), top)))
    return {"brightness": clip((.46 - middle) * 90, -18, 32), "contrast": clip((.80 - (high - low)) * 60, 0, 28),
            "shadows": clip((.10 - low) * 160, 0, 22), "highlights": clip((.90 - high) * 60, -14, 12),
            "saturation": 0 if spread < .03 else clip((.30 - spread) * 60, 0, 16), "sharpness": 18}


# ---------------------------------------------------------------- salvar
def free_name(folder: Path, stem: str, suffix: str = ".jpg") -> Path:
    stem = re.sub(r"_EDITADA(?: \d+)?$", "", stem)[:120]
    for number in range(1, 10_000):
        path = folder / (f"{stem}_EDITADA{suffix}" if number == 1 else f"{stem}_EDITADA {number}{suffix}")
        if not path.exists():
            return path
    raise OSError("Há cópias demais desta foto. Mude o nome da original.")


def save(image: Image.Image, folder: Path, stem: str, png: bool = False, quality: int = 95) -> Path:
    """Grava uma cópia nova: PNG se pedido ou se o fundo é transparente, JPG nos outros casos."""
    folder.mkdir(parents=True, exist_ok=True)
    suffix = ".png" if png or image.mode == "RGBA" else ".jpg"
    handle, partial = tempfile.mkstemp(prefix=".foto_", suffix=".part", dir=folder)
    try:
        with os.fdopen(handle, "wb") as output:
            if suffix == ".png":
                image.save(output, "PNG", compress_level=6)
            else:
                image.save(output, "JPEG", quality=quality, subsampling=0 if quality >= 90 else 2, optimize=True)
        with Image.open(partial) as check:  # confere o arquivo antes de dar o nome final
            check.load()
            if check.size != image.size:
                raise OSError("A foto não foi gravada por inteiro.")
        target = free_name(folder, stem, suffix)
        os.rename(partial, target)  # no Windows falha se o nome já existir: nunca troca outra foto
    except BaseException:
        Path(partial).unlink(missing_ok=True)
        raise
    return target


# ---------------------------------------------------------------- filtro para vídeo
def write_cube(name: str, strength: int, path: Path) -> Path:
    """Grava o filtro como tabela .cube, que o FFmpeg lê com lut3d. A vinheta não entra."""
    table = np.asarray(_table(name, strength).table, dtype=np.float32).reshape(-1, 3)
    lines = [f"LUT_3D_SIZE {GRID}", *(f"{red:.6f} {green:.6f} {blue:.6f}" for red, green, blue in table)]
    Path(path).write_text("\n".join(lines) + "\n", encoding="ascii")
    return Path(path)


# ---------------------------------------------------------------- aprender um filtro
def _terms(rgb):
    """Todos os produtos de R, G e B até o terceiro grau."""
    red, green, blue = np.moveaxis(rgb, -1, 0)
    return np.stack([red ** i * green ** j * blue ** k for i in range(4) for j in range(4 - i) for k in range(4 - i - j)], -1)


def learn(before: Image.Image, after: Image.Image, name: str, folder: Path = MINE) -> float:
    """Descobre a mudança de cor entre a mesma foto sem e com filtro e guarda como filtro novo.

    Devolve o erro médio em níveis de 0 a 255. Só cor é aprendida: moldura, brilho e cantos escuros ficam de fora.
    """
    name = " ".join(name.split())
    if not re.fullmatch(r"[\w &+-]{1,18}", name):
        raise ValueError("Dê um nome curto ao filtro, só com letras e números.")
    if name.casefold() in {item.casefold() for item in FILTERS}:
        raise ValueError("Já existe um filtro com esse nome. Escolha outro.")
    if abs(math.log((before.width / before.height) / (after.width / after.height))) > .03:
        raise ValueError("As duas fotos têm formatos diferentes. Use a mesma foto, sem cortar.")
    size = (300, max(40, round(300 * before.height / before.width)))
    pair = [np.asarray(item.convert("RGB").resize(size, Image.Resampling.BOX).filter(ImageFilter.BoxBlur(1)),
                       dtype=np.float64) / 255 for item in (before, after)]
    # Só o miolo: os cantos podem ter vinheta.
    rows, columns = round(size[1] * .12), round(size[0] * .12)
    first, second = (item[rows:-rows, columns:-columns] for item in pair)
    light = [item @ LUMA for item in (first, second)]
    shape = [np.stack(np.gradient(item)).ravel() for item in light]
    if min(item.std() for item in shape) < 1e-4 or np.corrcoef(*shape)[0, 1] < .75:
        raise ValueError("Não parecem ser a mesma foto. Use a foto original e a mesma foto com o filtro.")
    x, y = first.reshape(-1, 3), second.reshape(-1, 3)
    axis = np.linspace(0, 1, GRID)
    blue, green, red = np.meshgrid(axis, axis, axis, indexing="ij")
    grid = np.stack((red, green, blue), axis=-1)
    base = _terms(x)
    keep = np.ones(len(x), dtype=bool)
    for _ in range(3):  # tira da conta pontos que não seguem o filtro (texto, figurinha)
        rows_kept = base[keep]
        # A penalidade puxa para "não mudar" nas cores que não aparecem na foto.
        weights = np.linalg.solve(rows_kept.T @ rows_kept + 2e-4 * len(rows_kept) * np.eye(base.shape[1]),
                                  rows_kept.T @ (y - x)[keep])
        error = np.abs(base @ weights + x - y).mean(-1)
        keep = error <= max(.02, np.percentile(error, 92))
    # Longe das cores vistas, a curva não é confiável: cai para a mudança média daquela claridade.
    cells = np.clip((x * 8).astype(int), 0, 7)
    seen = np.zeros((8, 8, 8))
    np.add.at(seen, (cells[:, 2], cells[:, 1], cells[:, 0]), 1)
    trust = np.asarray(seen > 3, dtype=np.float64)
    for _ in range(2):
        padded = np.pad(trust, 1)
        near = sum(np.roll(padded, step, axis)[1:-1, 1:-1, 1:-1] for axis in range(3) for step in (-1, 1)) / 6
        trust = np.maximum(trust, near)
    place = np.linspace(0, 7, GRID)
    for direction in range(3):
        trust = np.apply_along_axis(lambda line: np.interp(place, np.arange(8), line), direction, trust)
    level = np.clip(((x @ LUMA) * 16).astype(int), 0, 15)
    amount = np.bincount(level, minlength=16)
    middle = (np.arange(16) + .5) / 16
    known = amount > 5
    typical = np.stack([np.interp(grid @ LUMA, middle[known], np.bincount(level, (y - x)[:, channel], 16)[known]
                                  / amount[known]) for channel in range(3)], -1)
    trust = trust[..., None]
    table = np.clip(grid + trust * (_terms(grid) @ weights) + (1 - trust) * typical, 0, 1)
    folder.mkdir(parents=True, exist_ok=True)
    target, partial = folder / f"{name}.cube", folder / f".{name}.part"
    lines = [f"LUT_3D_SIZE {GRID}", *(f"{red:.6f} {green:.6f} {blue:.6f}" for red, green, blue in table.reshape(-1, 3))]
    partial.write_text("\n".join(lines) + "\n", encoding="ascii")
    os.replace(partial, target)
    FILTERS[name] = dict(like="que você ensinou", table=table)
    made = np.asarray(color(Image.fromarray((first * 255 + .5).astype(np.uint8)), Edits(filter=name)), dtype=np.float64)
    return float(np.median(np.abs(made - second * 255)))


def forget(name: str, folder: Path = MINE) -> None:
    """Tira um filtro ensinado; os que vieram com o programa ficam."""
    if name in BUILT_IN or name not in FILTERS:
        return
    (folder / f"{name}.cube").unlink(missing_ok=True)
    del FILTERS[name]
    _table.cache_clear()


load_mine()
