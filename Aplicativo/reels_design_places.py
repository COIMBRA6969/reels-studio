"""Acha onde ficam as fotos dentro da imagem de um modelo: retângulos, círculos e o quadro verde do CapCut."""
from __future__ import annotations

import numpy as np
from PIL import Image

WIDE = 300
MOST = 6


def _runs(mask: np.ndarray, least: int, gap: int = 2) -> list[tuple[int, int, int]]:
    """Traços retos de pé: (coluna, começo, fim)."""
    out = []
    for x in range(mask.shape[1]):
        on = np.flatnonzero(mask[:, x])
        if len(on) < least * .7:
            continue
        cut = np.flatnonzero(np.diff(on) > gap + 1)
        out += [(x, int(a), int(b) + 1) for a, b in zip(on[np.r_[0, cut + 1]], on[np.r_[cut, len(on) - 1]]) if b - a + 1 >= least]
    return out


def _texture(gray: np.ndarray) -> np.ndarray:
    """Onde há muitos tons por perto, como numa foto (janela de 7 x 7)."""
    padded = np.pad(gray, ((4, 3), (4, 3)), "edge").astype(np.float64)

    def mean(values):
        total = values.cumsum(0).cumsum(1)
        return (total[7:, 7:] - total[:-7, 7:] - total[7:, :-7] + total[:-7, :-7]) / 49
    return np.sqrt(np.maximum(0, mean(padded ** 2) - mean(padded) ** 2)) > 5


def find(image: Image.Image) -> list[dict]:
    """[{"caixa": [esquerda, topo, direita, baixo] em frações, "redonda": bool}], na ordem de leitura."""
    small = image.convert("RGB").resize((WIDE, min(900, max(60, round(WIDE * image.height / image.width)))), Image.Resampling.BOX)
    pixels, gray = np.asarray(small, np.int16), np.asarray(small.convert("L"), np.float32)
    high, wide = gray.shape
    across, down = np.zeros((high, wide + 1), bool), np.zeros((high + 1, wide), bool)
    across[:, 1:-1] = np.abs(np.diff(pixels, axis=1)).max(2) > 16
    down[1:-1] = np.abs(np.diff(pixels, axis=0)).max(2) > 16
    thick_v, thick_h = across.copy(), down.copy()
    thick_v[:, 1:] |= across[:, :-1]
    thick_v[:, :-1] |= across[:, 1:]
    thick_h[1:] |= down[:-1]
    thick_h[:-1] |= down[1:]
    sum_v = np.vstack([np.zeros((1, wide + 1)), thick_v.cumsum(0)])
    sum_h = np.hstack([np.zeros((high + 1, 1)), thick_h.cumsum(1)])
    green = (pixels[..., 1] > 150) & (pixels[..., 0] < 120) & (pixels[..., 2] < 120)
    busy = _texture(gray) | green
    totals = [np.pad(item.astype(np.float64).cumsum(0).cumsum(1), ((1, 0), (1, 0))) for item in (busy, green)]
    share = lambda total, l, t, r, d: (total[d, r] - total[t, r] - total[d, l] + total[t, l]) / ((r - l) * (d - t))
    least, found = max(12, round(wide * .12)), []
    uprights = sorted(_runs(across, least))[:700]
    for number, (left, a0, a1) in enumerate(uprights):
        for right, b0, b1 in uprights[number + 1:]:
            low, top = min(a1, b1), max(a0, b0)
            if right - left < least or low - top < least:
                continue
            cover = (sum_h[:, right] - sum_h[:, left]) / (right - left)
            rows = np.flatnonzero(cover > .78)
            tops, downs = rows[(rows >= top - 3) & (rows <= low - least)], rows[(rows <= low + 3) & (rows >= top + least)]
            if len(tops) > 12 or len(downs) > 12:  # textura de foto: ficam as linhas mais fortes
                tops, downs = (sorted(item, key=lambda y: -cover[y])[:12] for item in (tops, downs))
            for up in tops:
                for bottom in downs:
                    tall = bottom - up
                    if tall < least:
                        continue
                    size = (right - left) * tall / (wide * high)
                    sides = min((sum_v[bottom, left] - sum_v[up, left]) / tall, (sum_v[bottom, right] - sum_v[up, right]) / tall, cover[up], cover[bottom])
                    if sides < .78 or size > .8 or not .3 < (right - left) / tall < 3.4:
                        continue
                    box, is_green = (left, up, right, bottom), share(totals[1], left, up, right, bottom) > .8
                    full = share(totals[0], left, up, right, bottom)
                    score = sides * (.45 + .55 * full) * size ** .12
                    if is_green and size > .012 or size > .024 and full > .22 and score > .53:
                        found.append((score + is_green, box, False))
    found += [(score, box, True) for score, box in _circles(gray, totals[0], share, wide, high)]
    found.sort(key=lambda item: -item[0])
    apart = lambda one, two: min(one[2], two[2]) - max(one[0], two[0]) <= 3 or min(one[3], two[3]) - max(one[1], two[1]) <= 3
    for best in [item for item in found[:60] if not item[2]]:  # uma fileira de fotos também parece uma foto só
        inner: list = []
        for item in found:
            box = item[1]
            if item[0] > .62 * found[0][0] and best[1][0] - 2 <= box[0] and best[1][1] - 2 <= box[1] and box[2] <= best[1][2] + 2 and box[3] <= best[1][3] + 2 and \
                    (box[2] - box[0]) * (box[3] - box[1]) < .6 * (best[1][2] - best[1][0]) * (best[1][3] - best[1][1]) and all(apart(box, other[1]) for other in inner):
                inner.append(item)
        areas = [(item[1][2] - item[1][0]) * (item[1][3] - item[1][1]) for item in inner]
        if len(inner) > 1 and min(areas) > .6 * max(areas) and sum(areas) > .55 * (best[1][2] - best[1][0]) * (best[1][3] - best[1][1]):
            found = [(found[0][0], *item[1:]) for item in inner] + [item for item in found if all(apart(item[1], other[1]) for other in inner)]
            break
    kept: list = []
    for score, box, is_round in found:
        if score < .72 * found[0][0]:
            break
        if all(apart(box, other) for _s, other, _r in kept):
            kept.append((score, box, is_round))
    kept = sorted(kept[:MOST], key=lambda item: (round(item[1][1] / high * 8), item[1][0]))
    return [{"caixa": [round(float(value) / by, 4) for value, by in zip(box, (wide, high) * 2)], "redonda": is_round} for _score, box, is_round in kept]


def _circles(gray: np.ndarray, total, share, wide: int, high: int) -> list:
    """Foto redonda: a borda precisa ser quase inteira e apontar sempre para o centro (textura também tem traço, mas para todo lado)."""
    down, side = np.gradient(gray)
    power = np.hypot(down, side)
    edges = power > 7
    down, side = down / np.maximum(power, 1e-6), side / np.maximum(power, 1e-6)
    angles = np.linspace(0, 2 * np.pi, 72, endpoint=False)
    near = edges.copy()
    near[1:] |= edges[:-1]
    near[:, 1:] |= edges[:, :-1]
    best = []
    for radius in range(round(wide * .12), round(min(wide, high) * .49), 2):
        dx, dy = np.round(np.cos(angles) * radius).astype(int), np.round(np.sin(angles) * radius).astype(int)
        ys, xs = np.mgrid[radius:high - radius:3, radius:wide - radius:3]
        if not ys.size:
            break
        hits = near[ys[..., None] + dy, xs[..., None] + dx].mean(2)
        for y, x in np.argwhere(hits > .88)[:200]:
            cy, cx, inner = int(ys[y, x]), int(xs[y, x]), round(radius * .7)
            aim = np.zeros(len(angles))
            for more in (-1, 0, 1):
                py, px = np.clip(cy + np.round(np.sin(angles) * (radius + more)).astype(int), 0, high - 1), np.clip(cx + np.round(np.cos(angles) * (radius + more)).astype(int), 0, wide - 1)
                aim = np.maximum(aim, np.abs(down[py, px] * np.sin(angles) + side[py, px] * np.cos(angles)) * edges[py, px])
            if (aim > .88).mean() < .88:
                continue
            full = share(total, cx - inner, cy - inner, cx + inner, cy + inner)
            # numa textura qualquer círculo "acerta": o de verdade é mais forte que os de raio vizinho
            beside = np.mean([near[np.clip(cy + np.round(np.sin(angles) * other).astype(int), 0, high - 1),
                                   np.clip(cx + np.round(np.cos(angles) * other).astype(int), 0, wide - 1)].mean() for other in (radius * .75, radius * .55)])
            if full > .3 and beside < .75:
                best.append((float(hits[y, x]) * (.45 + .55 * full) * (3.14 * radius * radius / (wide * high)) ** .12, (cx - radius, cy - radius, cx + radius, cy + radius)))
    return best
