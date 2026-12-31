"""Filtros da própria pessoa: do Lightroom (.xmp, .lrtemplate, .dng), tabela .cube, um .zip com vários,
os ajustes que estão na tela ou o estilo de uma foto de exemplo.

Todo filtro vira uma tabela de cor em Filtros/<nome>.cube, a mesma usada na foto e nos vídeos. Só cor e luz cabem nela:
nitidez, grão, cantos escuros e pincéis ficam de fora. A conta imita a do Lightroom; não é o programa da Adobe.
"""
from __future__ import annotations

import colorsys
import math
import os
from pathlib import Path
import re
import zipfile

import numpy as np
from PIL import Image

import reels_photo_edit as engine
from reels_photo_edit import GRID, LUMA

KINDS = (".xmp", ".lrtemplate", ".dng", ".cube", ".zip")
BIGGEST = 60 << 20
COLORS = {"Red": 0.0, "Orange": 30 / 360, "Yellow": 60 / 360, "Green": 120 / 360, "Aqua": 180 / 360, "Blue": 240 / 360,
          "Purple": 275 / 360, "Magenta": 310 / 360}
PRIMARIES = {"Red": 0.0, "Green": 1 / 3, "Blue": 2 / 3}
CURVES = ("ToneCurvePV2012", "ToneCurvePV2012Red", "ToneCurvePV2012Green", "ToneCurvePV2012Blue")


# ---------------------------------------------------------------- leitura
def _numbers(pairs) -> dict:
    found = {}
    for name, value in pairs:
        text = value.strip().strip('"')
        if re.fullmatch(r"[+-]?\d+(?:\.\d+)?", text):
            found[name] = float(text)
        elif text.casefold() in ("true", "false"):
            found[name] = float(text.casefold() == "true")
    return found


def read_xmp(text: str) -> tuple[str, dict]:
    """(nome, ajustes) de um predefinido .xmp, ou do trecho XMP guardado num .dng."""
    found = _numbers(re.findall(r'crs:(\w+)\s*=\s*"([^"]*)"', text) + re.findall(r"<crs:(\w+)>([^<]*)</crs:\1>", text))
    for curve in CURVES:
        block = re.search(rf"<crs:{curve}>(.*?)</crs:{curve}>", text, re.S)
        if block:
            points = [tuple(map(float, pair)) for pair in re.findall(r"<rdf:li>\s*([\d.]+)\s*,\s*([\d.]+)\s*</rdf:li>", block[1])]
            if len(points) >= 2:
                found[curve] = points
    if re.search(r'crs:(?:RGBTable|LookTable)\s*=\s*"\w', text):
        found["tabela"] = 1.0
    name = re.search(r"<crs:Name>.*?<rdf:li[^>]*>([^<]+)</rdf:li>", text, re.S)
    return (name[1].strip() if name else ""), found


def read_template(text: str) -> tuple[str, dict]:
    """(nome, ajustes) do formato antigo, .lrtemplate."""
    found = _numbers(re.findall(r"^\s*(\w+)\s*=\s*([^,{}\n]+),?\s*$", text, re.M))
    for curve in CURVES:
        block = re.search(rf"\b{curve}\s*=\s*\{{([^}}]*)\}}", text)
        if block:
            flat = [float(item) for item in re.findall(r"[\d.]+", block[1])]
            if len(flat) >= 4 and len(flat) % 2 == 0:
                found[curve] = list(zip(flat[::2], flat[1::2]))
    name = re.search(r'\btitle\s*=\s*"([^"]+)"', text) or re.search(r'\binternalName\s*=\s*"([^"]+)"', text)
    return (name[1] if name else ""), found


def read_cube(text: str) -> np.ndarray:
    """Tabela .cube 3D de qualquer tamanho, passada para o tamanho usado aqui."""
    size, rows, low, high = 0, [], np.zeros(3), np.ones(3)
    for line in text.splitlines():
        words = line.split()
        if not words or words[0].startswith("#") or words[0] == "TITLE":
            continue
        if words[0] == "LUT_3D_SIZE":
            size = int(words[1])
        elif words[0] == "DOMAIN_MIN":
            low = np.array(words[1:4], dtype=np.float64)
        elif words[0] == "DOMAIN_MAX":
            high = np.array(words[1:4], dtype=np.float64)
        elif re.match(r"[-+.\d]", words[0]):
            rows.append(words[:3])
        else:
            raise ValueError("esse tipo de tabela .cube não serve. Use uma tabela 3D.")
    if not 2 <= size <= 129 or len(rows) != size ** 3 or not (high > low).all():
        raise ValueError("essa tabela .cube está incompleta.")
    table = np.array(rows, dtype=np.float64).reshape(size, size, size, 3)
    if not np.isfinite(table).all():
        raise ValueError("essa tabela .cube está com defeito.")
    place = np.clip((_grid() - low) / (high - low), 0, 1) * (size - 1)
    corner = np.minimum(place.astype(int), size - 2)
    part, made = place - corner, np.zeros((GRID, GRID, GRID, 3))
    for number in range(8):
        step = [number >> bit & 1 for bit in range(3)]
        weight = np.prod([part[..., n] if step[n] else 1 - part[..., n] for n in range(3)], axis=0)
        made += weight[..., None] * table[corner[..., 2] + step[2], corner[..., 1] + step[1], corner[..., 0] + step[0]]
    return np.clip(made, 0, 1)


# ---------------------------------------------------------------- conta do Lightroom
def _grid() -> np.ndarray:
    axis = np.linspace(0, 1, GRID)
    blue, green, red = np.meshgrid(axis, axis, axis, indexing="ij")
    return np.stack((red, green, blue), axis=-1)


def _linear(rgb):
    return np.where(rgb <= .04045, rgb / 12.92, ((np.maximum(rgb, 0) + .055) / 1.055) ** 2.4)


def _screen(linear):
    return np.where(linear <= .0031308, linear * 12.92, 1.055 * np.maximum(linear, 1e-9) ** (1 / 2.4) - .055)


def _expose(rgb, stops: float):
    made = _screen(_linear(rgb) * 2.0 ** stops)
    if stops <= 0:
        return made
    soft = np.where(made > .8, .8 + .2 * (1 - np.exp(-(made - .8) / .2)), made)  # claro chega no branco devagar
    weight = min(1.0, stops)
    return np.clip(made, 0, 1) * (1 - weight) + soft * weight


def _curve(points):
    """Curva suave pelos pontos (0 a 255), sem passar do ponto entre um e outro."""
    points = sorted(dict(points).items())
    if len(points) < 2:
        return lambda value: value
    x, y = (np.array(values, dtype=np.float64) / 255 for values in zip(*points))
    slope = np.diff(y) / np.diff(x)
    rising = slope[:-1] * slope[1:] > 0
    inner = np.where(rising, 2 * slope[:-1] * slope[1:] / np.where(rising, slope[:-1] + slope[1:], 1), 0)
    ends = np.concatenate(([slope[0]], inner, [slope[-1]]))

    def read(value):
        value = np.clip(value, x[0], x[-1])
        at = np.clip(np.searchsorted(x, value, side="right") - 1, 0, len(x) - 2)
        wide = x[at + 1] - x[at]
        t = (value - x[at]) / wide
        return ((1 + 2 * t) * (1 - t) ** 2 * y[at] + t * (1 - t) ** 2 * wide * ends[at]
                + t * t * (3 - 2 * t) * y[at + 1] + t * t * (t - 1) * wide * ends[at + 1])
    return read


def build(found: dict) -> np.ndarray:
    """A tabela de cor de um conjunto de ajustes do Lightroom."""
    raw = lambda name: found[name] if isinstance(found.get(name), float) else 0.0
    get = lambda *names: next((raw(name) for name in names if name in found), 0.0) / 100
    rgb = _grid()
    warmth, tint = get("IncrementalTemperature") * .6, get("IncrementalTint") * .5
    if not warmth and 1500 < raw("Temperature") < 50000:  # valor de foto crua: conta a partir da luz do dia
        warmth = float(np.clip(math.log2(raw("Temperature") / 5500) * .5, -.5, .5))
        tint = float(np.clip((raw("Tint") - 5) / 150 * .4, -.4, .4))
    rgb = engine._tone(rgb, warmth=warmth, tint=tint)
    stops = raw("Exposure2012") if "Exposure2012" in found else raw("Exposure")
    if stops:
        rgb = np.clip(_expose(rgb, float(np.clip(stops, -5, 5))), 0, 1)
    rgb = engine._tone(rgb, haze=get("Dehaze") * .8, highlights=get("Highlights2012"), shadows=get("Shadows2012"))
    rgb = np.clip(rgb + .16 * get("Whites2012") * rgb ** 3 + .16 * get("Blacks2012") * (1 - rgb) ** 4, 0, 1)
    rgb = engine._tone(rgb, contrast=get("Contrast2012", "Contrast") * .6)
    parts = [get(name) for name in ("ParametricShadows", "ParametricDarks", "ParametricLights", "ParametricHighlights")]
    if any(parts):
        shift = sum(.12 * amount * np.exp(-((rgb - centre) / .17) ** 2) for amount, centre in zip(parts, (.125, .375, .625, .875)))
        rgb = np.clip(rgb + shift * np.minimum(1, 8 * rgb * (1 - rgb)), 0, 1)
    if CURVES[0] in found:
        rgb = np.clip(_curve(found[CURVES[0]])(rgb), 0, 1)
    for channel, name in enumerate(CURVES[1:]):
        if name in found:
            rgb[..., channel] = np.clip(_curve(found[name])(rgb[..., channel]), 0, 1)
    gray = bool(raw("ConvertToGrayscale")) or raw("Saturation") == -100
    mix = [(name, raw(f"HueAdjustment{name}"), raw(f"SaturationAdjustment{name}"),
            raw(f"GrayMixer{name}" if gray and f"GrayMixer{name}" in found else f"LuminanceAdjustment{name}")) for name in COLORS]
    if any(any(item[1:]) for item in mix):
        rgb = np.clip(engine._mix(rgb, mix, COLORS), 0, 1)
    base = [(name, raw(f"{name}Hue") * .7, raw(f"{name}Saturation") * .5, 0.0) for name in PRIMARIES]
    if any(any(item[1:]) for item in base):
        rgb = np.clip(engine._mix(rgb, base, PRIMARIES), 0, 1)
    if gray:
        rgb = np.repeat((rgb @ LUMA)[..., None], 3, axis=-1)
    else:
        vibrance, saturation = get("Vibrance"), get("Saturation")
        if vibrance:  # mexe mais nas cores fracas
            level, spread = (rgb @ LUMA)[..., None], rgb.max(-1, keepdims=True) - rgb.min(-1, keepdims=True)
            rgb = np.clip(level + (rgb - level) * (1 + .7 * vibrance * (1 - spread if vibrance > 0 else 1)), 0, 1)
        rgb = engine._tone(rgb, saturation=saturation * (.8 if saturation > 0 else 1))
    paint = lambda hue, force: (colorsys.hsv_to_rgb(hue / 360 % 1, 1, 1), force * .42) if force else None
    balance = get("SplitToningBalance")
    rgb = engine._tone(rgb, shade=paint(raw("SplitToningShadowHue"), get("SplitToningShadowSaturation") * (1 - .5 * balance)),
                       light=paint(raw("SplitToningHighlightHue"), get("SplitToningHighlightSaturation") * (1 + .5 * balance)))
    weights = {"Shadow": lambda v: (1 - v) ** 3, "Midtone": lambda v: 4 * v * (1 - v), "Highlight": lambda v: v ** 3,
               "Global": lambda v: np.minimum(1, 6 * v * (1 - v))}
    for area in ("Midtone", "Global"):
        force = get(f"ColorGrade{area}Sat")
        if force:
            shade = np.array(colorsys.hsv_to_rgb(raw(f"ColorGrade{area}Hue") / 360 % 1, 1, 1))
            rgb = rgb + force * .3 * (shade - shade @ LUMA) * weights[area](np.clip(rgb @ LUMA, 0, 1)[..., None])
    for area, weight in weights.items():
        light = get(f"ColorGrade{area}Lum")
        if light:
            rgb = rgb + .15 * light * weight(np.clip(rgb, 0, 1))
    return np.clip(rgb, 0, 1)


# ---------------------------------------------------------------- estilo de uma foto de exemplo
_TO_XYZ = np.array([[.4124564, .3575761, .1804375], [.2126729, .7151522, .0721750], [.0193339, .1191920, .9503041]])
_WHITE = _TO_XYZ.sum(1)


def _lab(rgb):
    xyz = _linear(rgb) @ _TO_XYZ.T / _WHITE
    bent = np.where(xyz > .008856, np.cbrt(xyz), 7.787 * xyz + 16 / 116)
    return np.stack((116 * bent[..., 1] - 16, 500 * (bent[..., 0] - bent[..., 1]), 200 * (bent[..., 1] - bent[..., 2])), -1)


def _unlab(lab):
    y = (lab[..., 0] + 16) / 116
    bent = np.stack((y + lab[..., 1] / 500, y, y - lab[..., 2] / 200), -1)
    xyz = np.where(bent > .206893, bent ** 3, (bent - 16 / 116) / 7.787) * _WHITE
    return np.clip(_screen(xyz @ np.linalg.inv(_TO_XYZ).T), 0, 1)


def like(photo: Image.Image, example: Image.Image) -> np.ndarray:
    """Tabela que leva a luz e as cores de ``photo`` para perto das de ``example``. O assunto das fotos pode ser outro."""
    first, second = (_lab(np.asarray(item.convert("RGB").resize((200, max(20, min(600, round(200 * item.height / item.width)))),
                                                             Image.Resampling.BOX), dtype=np.float64).reshape(-1, 3) / 255)
                     for item in (photo, example))
    # Luz: aproxima a distribuição de claros e escuros, sem inclinação exagerada.
    steps = np.linspace(1, 99, 25)
    x, y = (np.percentile(item[:, 0], steps) for item in (first, second))
    axis = np.linspace(0, 100, 101)
    x = np.maximum.accumulate(x + np.arange(len(x)) * 1e-3)
    wanted = np.interp(axis, np.concatenate(([0], x, [100.1])), np.concatenate(([max(0, y[0] - x[0]) * .8], y, [min(100, 100 + (y[-1] - x[-1]) * .5)])))
    move = np.convolve(np.pad((wanted - axis) * .9, 8, mode="edge"), np.hanning(17) / np.hanning(17).sum(), mode="valid")
    curve = axis[0] + move[0] + np.concatenate(([0], np.cumsum(np.clip(1 + np.diff(move), .35, 2.2))))
    middle = np.interp(np.median(first[:, 0]), axis, axis + move) - np.interp(np.median(first[:, 0]), axis, curve)
    curve = np.clip(curve + middle, 0, 100)

    # Cor: em sombras, meios e claros, leva a média e a força das cores.
    def zone(level):
        return [np.exp(-((level - centre) / 24) ** 2) for centre in (18, 50, 82)]

    def facts(item):
        found = []
        for weight in zone(item[:, 0]):
            calm = weight * np.exp(-np.hypot(item[:, 1], item[:, 2]) / 35)  # cinzas mostram o tom da edição; cor forte é do assunto
            total = calm.sum() + 1e-6
            centre = (calm[:, None] * item[:, 1:]).sum(0) / total
            force = (weight * np.hypot(item[:, 1], item[:, 2])).sum() / (weight.sum() + 1e-6)
            found.append((centre, force, weight.sum() / len(item)))
        return found
    grid = _lab(_grid())
    old, made = zone(grid[..., 0]), np.zeros(grid[..., 1:].shape)
    share = sum(old)
    for weight, (from_, weak, here), (to, strong, there) in zip(old, facts(first), facts(second)):
        sure = min(1.0, here / .06, there / .06)  # zona quase vazia numa das fotos não decide nada
        shift = np.clip((to - from_) * .8, -22, 22) * sure
        force = 1 + (float(np.clip((strong + 3) / (weak + 3), .45, 1.7)) - 1) * .75 * sure
        made += (weight / share)[..., None] * (grid[..., 1:] * force + shift)
    if np.percentile(np.hypot(second[:, 1], second[:, 2]), 95) < 4:  # exemplo em preto e branco
        made[:] = 0
        grid[..., 1:] = 0
    ends = np.clip(np.minimum(grid[..., 0], 100 - grid[..., 0]) / 10, 0, 1)[..., None]  # preto e branco puros não ganham cor forte
    color = grid[..., 1:] + (made - grid[..., 1:]) * (.35 + .65 * ends)
    return _unlab(np.concatenate((np.interp(grid[..., 0], axis, curve)[..., None], color), -1))


# ---------------------------------------------------------------- guardar
def free(name: str) -> str:
    """Nome curto, sem caracteres que o Windows não aceita e sem repetir outro filtro."""
    name = " ".join(re.sub(r"[^\w &+-]|_", " ", name).split())[:18].strip() or "Meu filtro"
    used, made, number = {item.casefold() for item in engine.FILTERS}, name, 1
    while made.casefold() in used:
        number += 1
        made = f"{name[:17 - len(str(number))].strip()} {number}"
    return made


def keep(name: str, table: np.ndarray, folder: Path, told: str) -> str:
    name = free(name)
    folder.mkdir(parents=True, exist_ok=True)
    partial = folder / f".{name}.part"
    lines = [f"LUT_3D_SIZE {GRID}", *(f"{red:.6f} {green:.6f} {blue:.6f}" for red, green, blue in table.reshape(-1, 3))]
    partial.write_text("\n".join(lines) + "\n", encoding="ascii")
    os.replace(partial, folder / f"{name}.cube")
    engine.FILTERS[name] = dict(like=told, table=table)
    return name


def from_edits(name: str, edits, folder: Path) -> str:
    """Guarda as cores que estão na tela (filtro e ajustes juntos) como um filtro só."""
    table = engine._table(edits.filter, edits.strength, edits.brightness, edits.contrast, edits.saturation, edits.warmth,
                          edits.highlights, edits.shadows, edits.fade, edits.tint, edits.haze, edits.mix, edits.exposure)
    values = np.asarray(table.table, dtype=np.float64).reshape(GRID, GRID, GRID, 3)
    return keep(name, np.clip(values, 0, 1), folder, "criado por você")


def _one(name: str, data: bytes) -> tuple[str, np.ndarray, bool]:
    kind, stem = Path(name).suffix.casefold(), Path(name).stem
    if kind == ".cube":
        return stem, read_cube(data.decode("utf-8", "replace")), False
    if kind == ".dng":
        packet = re.search(rb"<x:xmpmeta.*?</x:xmpmeta>", data, re.S)
        if packet is None:
            raise ValueError("essa foto DNG não tem filtro guardado.")
        data = packet[0]
    text = data.decode("utf-8-sig", "replace")
    title, found = read_template(text) if kind == ".lrtemplate" else read_xmp(text)
    table = build(found)
    if np.abs(table - _grid()).max() < .004:
        raise ValueError("esse filtro só usa um perfil da Adobe, que não abre fora do Lightroom." if found.get("tabela") else
                         "não achei ajuste de cor nesse arquivo.")
    return (title if kind != ".dng" and title else stem), table, bool(found.get("tabela"))


def bring(paths, folder: Path) -> tuple[list[str], list[str], bool]:
    """(filtros novos, problemas, algum veio incompleto) dos arquivos escolhidos."""
    made, wrong, partial = [], [], []

    def add(name: str, data: bytes) -> None:
        try:
            title, table, short = _one(name, data)
            made.append(keep(title, table, folder, "que você trouxe"))
            partial.append(short)
        except (ValueError, ArithmeticError, IndexError) as error:
            wrong.append(f"{Path(name).name}: {error}")

    for path in map(Path, paths):
        try:
            pack = path.suffix.casefold() == ".zip"
            if path.stat().st_size > (BIGGEST * 4 if pack else BIGGEST):
                raise ValueError("arquivo grande demais.")
            if not pack:
                add(path.name, path.read_bytes())
                continue
            with zipfile.ZipFile(path) as opened:
                inside = [item for item in opened.infolist() if not item.is_dir() and item.file_size <= BIGGEST
                          and Path(item.filename).suffix.casefold() in KINDS[:-1] and not Path(item.filename).name.startswith(".")]
                if not inside:
                    raise ValueError("não achei filtro dentro.")
                for item in inside[:100]:
                    add(item.filename, opened.read(item))
        except (OSError, ValueError, zipfile.BadZipFile, RuntimeError) as error:
            wrong.append(f"{path.name}: {error if type(error) is ValueError else 'não consegui abrir.'}")
    return made, wrong, any(partial)
