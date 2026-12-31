"""Texto e figurinha que se mexem: entrada e saída animadas e "Seguir" um ponto do vídeo.

A prévia e o vídeo salvo desenham com a mesma função (``layer``), então batem quadro a quadro.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import json
import math
from pathlib import Path
import subprocess

from PIL import Image

import reels_cut_extra as extra
import reels_cut_time as timing
import reels_stickers as stickers

ENTER = {"": "Nada", "surgir": "Surgir", "subir": "Subir", "crescer": "Crescer", "digitar": "Digitar"}  # "digitar": só texto
LEAVE = {"": "Nada", "surgir": "Sumir", "subir": "Descer", "crescer": "Encolher"}
TIME = .4  # segundos de cada animação
TRACK_WIDE, TRACK_RATE = 480, 15
GROW_LOST = 1.5  # "Esconder" que perdeu o alvo cobre uma área maior
GROW_HIDE = 1.25


@dataclass(frozen=True)
class Mark(stickers.Sticker):
    """Figurinha com animação ou presa a um ponto. ``follow``: (dx, dy, ((segundo do original, x, y, perdeu), …))."""
    enter: str = ""
    leave: str = ""
    follow: tuple = ()


def moving(item) -> bool:
    return bool(getattr(item, "enter", "") or getattr(item, "leave", "") or getattr(item, "follow", ()))


def mark(item, **changes):
    """A figurinha como ``Mark``, com as mudanças."""
    if not isinstance(item, Mark):
        item = Mark(**{name: getattr(item, name) for name in stickers.Sticker.__dataclass_fields__})
    return replace(item, **changes)


def _at(path, moment: float):
    """(x, y, perdeu) do alvo naquele segundo do original."""
    if moment <= path[0][0]:
        return path[0][1:]
    low, high = 0, len(path) - 1
    if moment >= path[high][0]:
        return path[high][1:]
    while high - low > 1:
        middle = (low + high) // 2
        low, high = (middle, high) if path[middle][0] <= moment else (low, middle)
    (a, x, y, lost), (b, u, v, gone) = path[low], path[high]
    part = (moment - a) / (b - a)
    return x + (u - x) * part, y + (v - y) * part, lost or gone


def placed(item, t: float, where):
    """O item no lugar em que está no segundo ``t`` do vídeo pronto. ``where(t, follow)`` -> (x, y, perdeu) ou None."""
    follow = getattr(item, "follow", ())
    found = where(t, follow) if follow and where else None
    if found is None:
        return item
    x, y, lost = found
    changes = dict(x=min(1.2, max(-.2, x + follow[0])), y=min(1.2, max(-.2, y + follow[1])))
    if getattr(item, "kind", "") == "esconder":  # com folga, e mais ainda se o alvo foi perdido
        changes["size"] = min(100, round(item.size * (GROW_LOST if lost else GROW_HIDE)))
    return replace(item, **changes)


def state(item, t: float) -> tuple[float, float, float, int | None]:
    """(opacidade, descida em fração da altura, tamanho, letras) no segundo ``t``."""
    length = max(.1, item.end - item.start)
    short = min(TIME, length / 2)
    alpha, drop, scale, letters = 1.0, 0.0, 1.0, None
    since, left = max(0.0, t - item.start), max(0.0, item.end - t)
    for kind, progress in ((getattr(item, "enter", ""), since / short), (getattr(item, "leave", ""), left / short)):
        if kind == "digitar" or not kind or progress >= 1:
            continue
        eased = 1 - (1 - max(0.0, progress)) ** 2
        if kind == "surgir":
            alpha *= eased
        elif kind == "subir":
            alpha *= eased
            drop += (1 - eased) * .06
        elif kind == "crescer":
            alpha *= min(1.0, eased * 2)
            scale *= .4 + .6 * eased
    if getattr(item, "enter", "") == "digitar":
        total = len(item.content)
        writing = min(1.5, length * .6)
        if since < writing:
            letters = max(1, math.ceil(total * since / writing))
    return round(alpha, 3), round(drop, 4), round(scale, 3), letters


def frame_key(item, t: float, where, size) -> tuple:
    there = placed(item, t, where)
    return (round(there.x * size[0]), round(there.y * size[1]), there.size, *state(item, t))


def layer(item, size: tuple[int, int], t: float, where=None) -> Image.Image:
    """O item sozinho, em fundo transparente do tamanho do quadro, como fica no segundo ``t``."""
    there = placed(item, t, where)
    alpha, drop, scale, letters = state(item, t)
    if isinstance(item, extra.Title):
        whole = extra.layer(there, size)
        if letters is not None:  # "digitar": o mesmo desenho, mostrado da esquerda para a direita
            box = whole.getbbox()
            if box:
                lines = max(1, len(there.content.splitlines()))
                part = letters / max(1, len(there.content))
                shown = Image.new("RGBA", size, (0, 0, 0, 0))
                high = (box[3] - box[1]) / lines
                for index in range(lines):
                    fill = min(1.0, max(0.0, part * lines - index))
                    piece = (box[0], round(box[1] + index * high), round(box[0] + (box[2] - box[0]) * fill),
                             round(box[1] + (index + 1) * high))
                    if piece[2] > piece[0]:
                        shown.paste(whole.crop(piece), piece[:2])
                whole = shown
    else:
        plain = stickers.Sticker(**{name: getattr(there, name) for name in stickers.Sticker.__dataclass_fields__})
        whole = stickers.layer([replace(plain, start=0.0, end=1e9)], size, 0.0)
    if scale == 1 and drop == 0 and alpha == 1:
        return whole
    made = Image.new("RGBA", size, (0, 0, 0, 0))
    box = whole.getbbox()
    if not box:
        return made
    part = whole.crop(box)
    cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    if scale != 1:
        part = part.resize((max(1, round(part.width * scale)), max(1, round(part.height * scale))), Image.Resampling.BILINEAR)
    if alpha != 1:
        part.putalpha(part.getchannel("A").point(lambda value: round(value * alpha)))
    made.paste(part, (round(cx - part.width / 2), round(cy - part.height / 2 + drop * size[1])))
    return made


def track(folder: Path, item, size, rate: int, offset: float, seconds: float, where, tag: str):
    """Sequência de imagens do item para o FFmpeg (lista concat). None se ele não aparece neste arquivo."""
    total = round(seconds * rate)
    first = max(0, math.ceil((item.start - offset) * rate - 1e-6))
    last = min(total, math.ceil((item.end - offset) * rate - 1e-6))
    if last <= first:
        return None
    blank = folder / f"vazio_{size[0]}x{size[1]}.png"
    if not blank.is_file():
        Image.new("RGBA", size, (0, 0, 0, 0)).save(blank, compress_level=1)
    runs, made = [], {}
    if first:
        runs.append([blank.name, first])
    for number in range(first, last):
        t = offset + number / rate
        key = frame_key(item, t, where, size)
        name = made.get(key)
        if name is None:
            name = made[key] = f"mov{tag}_{len(made)}.png"
            layer(item, size, t, where).save(folder / name, compress_level=1)
        if runs and runs[-1][0] == name:
            runs[-1][1] += 1
        else:
            runs.append([name, 1])
    runs.append([blank.name, 2])
    lines = ["ffconcat version 1.0"]
    for name, frames in runs:
        lines += [f"file {name}", f"duration {frames / rate:.6f}"]
    lines.append(f"file {blank.name}")
    listing = folder / f"mov{tag}.txt"
    listing.write_text("\n".join(lines) + "\n", encoding="ascii")
    return listing.name


def hide_graph(item, size, folder: Path, now: str, rate: int, offset: float, seconds: float, where, tag: str):
    """"Esconder" que acompanha o alvo: um quadriculado que se move. Devolve (filtros, saída)."""
    total = round(seconds * rate)
    first = max(0, math.floor((item.start - offset) * rate) - 1)
    last = min(total, math.ceil((item.end - offset) * rate) + 1)
    if last <= first:
        return [], now
    positions = []
    for number in range(first, last):
        t = min(item.end - 1e-3, max(item.start, offset + number / rate))
        positions.append(placed(item, t, where))
    big = max(there.size for there in positions)  # um tamanho só: o maior que foi preciso
    side = stickers.side_of(replace(item, size=big), size)
    wide = high = min(side // 2 * 2, min(size) // 2 * 2)
    spots, commands, before = [], [], None
    for index, there in enumerate(positions):
        left = min(size[0] - wide, max(0, round(there.x * size[0] - wide / 2))) // 2 * 2
        top = min(size[1] - high, max(0, round(there.y * size[1] - high / 2))) // 2 * 2
        spots.append((left, top))
        if (left, top) != before:
            at = max(0.0, (first + index - .5) / rate)
            commands.append(f"{at:.4f} crop@h{tag} x {left}, crop@h{tag} y {top}, "
                            f"overlay@o{tag} x {left}, overlay@o{tag} y {top};")
            before = (left, top)
    script = folder / f"segue{tag}.cmd"
    script.write_text("\n".join(commands) + "\n", encoding="ascii")
    cell = stickers.cells((0, 0, wide, high))
    begin, end = first / rate - .5 / rate, last / rate - .5 / rate
    left, top = spots[0]
    return [
        f"{now}sendcmd=f={script.name},scale=in_color_matrix=bt709:in_range=tv:out_range=pc:flags=accurate_rnd+full_chroma_int,"
        f"format=gbrp,split[whole{tag}][part{tag}]",
        f"[part{tag}]crop@h{tag}={wide}:{high}:{left}:{top}:exact=1,scale={max(1, wide // cell)}:{max(1, high // cell)}:flags=area,"
        f"scale={wide}:{high}:flags=neighbor[mosaic{tag}]",
        f"[whole{tag}][mosaic{tag}]overlay@o{tag}={left}:{top}:format=gbrp:eval=frame:enable='gte(t,{begin:.4f})*lt(t,{end:.4f})',"
        "scale=out_color_matrix=bt709:out_range=tv:flags=accurate_rnd+full_chroma_int,format=yuv420p,"
        f"setparams=range=limited:color_primaries=bt709:color_trc=bt709:colorspace=bt709[seg{tag}]",
    ], f"[seg{tag}]"


# ---------------------------------------------------------------- onde o ponto do original aparece
def output_point(x: float, y: float, source: tuple[int, int], look, placement, layout, first, zoomed: bool, center):
    """De fração do quadro original (como foi gravado) para fração do quadro do vídeo pronto."""
    if zoomed and look.zoom:
        near = 1 + look.zoom / 100
        half = .5 / near
        cx, cy = (min(1 - half, max(half, value)) for value in center)
        x, y = (x - (cx - half)) * near, (y - (cy - half)) * near
    for _turn in range(look.turns % 4):  # um quarto de volta no sentido do relógio
        x, y = 1 - y, x
    if look.flip:
        x = 1 - x
    width, height = source[::-1] if look.turns % 2 else source
    wide, tall = layout(*first, look)[:2]
    if placement is not None:  # enquadrado, ou um vídeo juntado num formato
        (wide, tall), (left, top, cw, ch), (vw, vh), (cornerx, cornery) = placement
        return (cornerx + (x * width - left) / cw * vw) / wide, (cornery + (y * height - top) / ch * vh) / tall
    if look.ratio == "original":
        if source == first:
            return x, y
        scale = min(first[0] / width, first[1] / height)  # juntado de outro tamanho, com sobra em volta
        return .5 + (x - .5) * width * scale / first[0], .5 + (y - .5) * height * scale / first[1]
    if look.fit == "cover":
        scale = max(wide / width, tall / height)
    else:
        scale = min(wide / width, tall / height)
    return .5 + (x - .5) * width * scale / wide, .5 + (y - .5) * height * scale / tall


# ---------------------------------------------------------------- seguir
def python_of(root: Path) -> Path | None:
    for name in ("scenes", "subject"):
        found = Path(root) / "Ferramentas" / "plugins" / name / "Scripts" / "python.exe"
        if found.is_file():
            return found
    return None


def follow(root: Path, encoder: Path, video: Path, size: tuple[int, int], start: float, end: float,
           box: tuple[float, float, float, float], backwards: bool = False) -> list:
    """Acompanha a área ``box`` (x, y do centro e largura, altura, em frações) de ``start`` a ``end`` (segundos do arquivo).

    ``backwards``: a área é a do último quadro e a procura anda para trás. Devolve [(segundo, x, y, perdeu)], em ordem.
    """
    python = python_of(root)
    if python is None:
        raise ValueError("A parte que segue o rosto não está instalada.")
    wide = TRACK_WIDE
    high = max(2, round(wide * size[1] / size[0] / 2) * 2)
    decode = extra.start([encoder, "-v", "error", "-nostdin", "-ss", f"{start:.4f}", "-t", f"{end - start:.4f}", "-i", video,
                          "-map", "0:V:0", "-vf", f"fps={TRACK_RATE},scale={wide}:{high},format=gray", "-f", "rawvideo", "-"],
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    track_it = extra.start([python, "-B", Path(__file__).with_name("reels_cut_track.py"), wide, high, *box],
                           stdin=subprocess.PIPE if backwards else decode.stdout, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE)
    try:
        if backwards:  # quadros pequenos e cinza: 2 minutos cabem em uns 230 MB
            frames = []
            while len(data := decode.stdout.read(wide * high)) == wide * high:
                frames.append(data)
            out = track_it.communicate(b"".join(reversed(frames)), timeout=600)[0]
        else:
            decode.stdout.close()
            out = track_it.communicate(timeout=600)[0]
        found = json.loads(out or b"[]")
    except (subprocess.TimeoutExpired, ValueError):
        track_it.kill()
        found = []
    finally:
        decode.kill()
        decode.wait()
    if not found:
        raise ValueError("Não consegui seguir esse ponto.")
    if backwards:
        found = found[::-1]
    return [(round(start + index / TRACK_RATE, 3), x, y, bool(lost)) for index, (x, y, lost) in enumerate(found)]
