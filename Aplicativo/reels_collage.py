"""Montagem de várias fotos numa só. Só contas, sem janela.

Um desenho é uma lista de retângulos (esquerda, topo, direita, baixo) em frações do quadro, um por foto.
"""
from __future__ import annotations

from dataclasses import dataclass

from PIL import Image, ImageDraw, ImageOps

MOST = 9
SHAPES = {"1:1": 1.0, "4:5": 4 / 5, "9:16": 9 / 16, "16:9": 16 / 9}
EDGE = 2160  # lado menor da montagem pronta
SMALLEST = .12  # menor pedaço que a pessoa consegue deixar ao arrastar uma divisória


@dataclass(frozen=True)
class Slot:
    """Como uma foto fica dentro do espaço dela."""
    photo: int  # número da foto
    zoom: float = 1.0  # 1 = cobre o espaço
    x: float = .5  # ponto da foto que fica no meio
    y: float = .5
    turns: int = 0
    flip: bool = False


def rows(*counts: int, weights=None) -> list:
    """Faixas de cima para baixo, cada uma com tantas fotos lado a lado."""
    weights = weights or [1] * len(counts)
    made, top = [], 0.0
    for count, weight in zip(counts, weights):
        down = top + weight / sum(weights)
        made += [(index / count, top, (index + 1) / count, down) for index in range(count)]
        top = down
    return [tuple(round(value, 5) for value in box) for box in made]


def columns(*counts: int, weights=None) -> list:
    return [(top, left, down, right) for left, top, right, down in rows(*counts, weights=weights)]


LAYOUTS = {
    1: [rows(1)],
    2: [columns(1, 1), rows(1, 1), columns(1, 1, weights=(2, 1)), rows(1, 1, weights=(2, 1))],
    3: [columns(1, 2), rows(1, 2), columns(2, 1), rows(2, 1), columns(1, 1, 1), rows(1, 1, 1), rows(1, 2, weights=(2, 1))],
    4: [rows(2, 2), columns(1, 3, weights=(2, 1)), rows(1, 3, weights=(2, 1)), columns(1, 1, 1, 1), rows(1, 1, 1, 1), rows(1, 2, 1), columns(3, 1, weights=(1, 2))],
    5: [rows(2, 3), rows(3, 2), columns(2, 3), columns(1, 4, weights=(2, 1)), rows(1, 4, weights=(3, 1)), rows(2, 1, 2)],
    6: [rows(2, 2, 2), rows(3, 3), rows(1, 2, 3), rows(1, 5, weights=(4, 1)), columns(1, 2, 3)],
    7: [rows(2, 3, 2), rows(3, 1, 3), rows(1, 3, 3), columns(2, 3, 2)],
    8: [rows(2, 2, 2, 2), rows(4, 4), rows(3, 2, 3), rows(2, 3, 3)],
    9: [rows(3, 3, 3), rows(2, 3, 4), rows(1, 4, 4, weights=(2, 1, 1)), columns(2, 3, 4)],
}


def size_of(shape: str, edge: int) -> tuple[int, int]:
    ratio = SHAPES[shape]
    return (edge, round(edge / ratio)) if ratio <= 1 else (round(edge * ratio), edge)


def placed(box, size: tuple[int, int], gap: float) -> tuple[int, int, int, int]:
    """Onde o espaço cai em pixels. ``gap`` é a largura da linha, em % do lado menor; ela também contorna a montagem."""
    line = gap / 100 * min(size)
    width, height = size[0] - line, size[1] - line
    left, top, right, down = box
    corner = round(left * width + line), round(top * height + line)
    return (*corner, max(corner[0] + 2, round(right * width)), max(corner[1] + 2, round(down * height)))


def turned(photo: Image.Image, slot: Slot) -> Image.Image:
    if slot.turns % 4:
        photo = photo.transpose({1: Image.Transpose.ROTATE_270, 2: Image.Transpose.ROTATE_180, 3: Image.Transpose.ROTATE_90}[slot.turns % 4])
    return ImageOps.mirror(photo) if slot.flip else photo


def view_of(photo: tuple[int, int], room: tuple[int, int], slot: Slot) -> tuple[float, float]:
    """Pedaço da foto (já girada) que aparece no espaço, em frações da largura e da altura dela."""
    width, height = photo if slot.turns % 2 == 0 else photo[::-1]
    scale = max(room[0] / width, room[1] / height) * slot.zoom
    return room[0] / scale / width, room[1] / scale / height


def settle(slot: Slot, photo: tuple[int, int], room: tuple[int, int]) -> Slot:
    """Não deixa aparecer espaço vazio."""
    from dataclasses import replace
    slot = replace(slot, zoom=min(max(slot.zoom, 1.0), 5.0))
    wide, tall = view_of(photo, room, slot)
    return replace(slot, x=min(max(slot.x, wide / 2), 1 - wide / 2), y=min(max(slot.y, tall / 2), 1 - tall / 2))


def lines(boxes) -> list[tuple[int, float, float, float]]:
    """Divisórias que dá para arrastar: (eixo 0=de pé 1=deitada, posição, começo, fim)."""
    found = {}
    for axis in (0, 1):
        for box in boxes:
            place = box[axis + 2]
            if place < .999:
                begin, end = found.get((axis, place), (1.0, 0.0))
                found[axis, place] = min(begin, box[1 - axis]), max(end, box[3 - axis])
    return [(axis, place, *span) for (axis, place), span in found.items()]


def push(boxes, axis: int, place: float, wanted: float) -> tuple[list, float]:
    """Leva uma divisória para outro lugar, com todas as fotos encostadas nela. Devolve (desenho novo, lugar final)."""
    low = max(box[axis] for box in boxes if abs(box[axis + 2] - place) < 1e-6) + SMALLEST
    high = min(box[axis + 2] for box in boxes if abs(box[axis] - place) < 1e-6) - SMALLEST
    if low > high:
        return list(boxes), place
    wanted = round(min(max(wanted, low), high), 5)
    made = []
    for box in boxes:
        box = list(box)
        for side in (axis, axis + 2):
            if abs(box[side] - place) < 1e-6:
                box[side] = wanted
        made.append(tuple(box))
    return made, wanted


def render(photos, slots, boxes, size: tuple[int, int], *, gap: float = 1.5, corner: int = 0, color: str = "#ffffff",
           fast: bool = False) -> Image.Image:
    """A montagem pronta. ``corner``: cantos redondos, 0 a 100."""
    made = Image.new("RGB", size, color)
    for slot, box in zip(slots, boxes):
        left, top, right, down = placed(box, size, gap)
        room = right - left, down - top
        photo = photos[slot.photo]
        slot = settle(slot, photo.size, room)
        photo = turned(photo, slot)
        wide, tall = view_of(photo.size, room, Slot(0, slot.zoom))
        area = ((slot.x - wide / 2) * photo.width, (slot.y - tall / 2) * photo.height, (slot.x + wide / 2) * photo.width, (slot.y + tall / 2) * photo.height)
        area = max(0, area[0]), max(0, area[1]), min(photo.width, area[2]), min(photo.height, area[3])
        piece = photo.resize(room, Image.Resampling.BILINEAR if fast else Image.Resampling.LANCZOS, box=area, reducing_gap=2.0)
        mask = None
        if corner:
            radius = corner / 200 * min(room)
            mask = Image.new("L", (room[0] * 2, room[1] * 2))
            ImageDraw.Draw(mask).rounded_rectangle((0, 0, room[0] * 2 - 1, room[1] * 2 - 1), radius * 2, fill=255)
            mask = mask.resize(room, Image.Resampling.BILINEAR)
        made.paste(piece, (left, top), mask)
    return made
