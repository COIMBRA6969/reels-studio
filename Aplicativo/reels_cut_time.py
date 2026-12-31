"""A conta de tempo do "Cortar vídeo", num lugar só. Sem janela e sem FFmpeg.

Os cortes são medidos no vídeo ORIGINAL (a linha do tempo dos vídeos juntados). ``plan`` transforma os
pedaços que ficam nos trechos que vão para o vídeo pronto, já com a velocidade de cada um, os momentos
congelados e o zoom. Legenda, textos, figurinhas, partes e conferência usam essa mesma conta.
"""

from __future__ import annotations

from dataclasses import dataclass

SPEEDS = (0.5, 1.0, 1.5, 2.0, 4.0)  # de um pedaço, além da velocidade do vídeo inteiro
HOLD_MOST = 5.0


@dataclass(frozen=True)
class Seg:
    source: int
    start: float  # no arquivo dele
    end: float
    at: float  # ``start`` na linha do tempo
    speed: float
    frames: int
    hold: bool = False  # imagem parada
    cut: bool = False  # começa depois de um corte ou de outro vídeo: é onde entra a passagem
    zoom: bool = False
    back: bool = False  # toca ao contrário


def merged(ranges) -> list[tuple[float, float]]:
    result: list[list[float]] = []
    for start, end in sorted((float(a), float(b)) for a, b in ranges):
        if result and start <= result[-1][1] + 1e-3:
            result[-1][1] = max(result[-1][1], end)
        elif end > start:
            result.append([start, end])
    return [(a, b) for a, b in result]


def missing(ranges, pieces, least: float = 1.0) -> list[tuple[float, float]]:
    """Trechos de ``pieces`` que não estão em ``ranges`` (a fala que ainda não foi ouvida)."""
    done, result = merged(ranges), []
    for start, end in pieces:
        for a, b in done:
            if b <= start or a >= end:
                continue
            if a - start >= least:
                result.append((start, a))
            start = max(start, b)
        if end - start >= least:
            result.append((start, end))
    return result


def set_speed(speeds, start: float, end: float, factor: float) -> tuple:
    """Os trechos com outra velocidade, depois de dar ``factor`` a [start, end]."""
    result = []
    for a, b, old in speeds:
        if b <= start or a >= end:
            result.append((a, b, old))
            continue
        if a < start - 1e-3:
            result.append((a, start, old))
        if b > end + 1e-3:
            result.append((end, b, old))
    if factor != 1:
        result.append((start, end, factor))
    return tuple(sorted(result))


def speed_at(speeds, moment: float) -> float:
    return next((factor for a, b, factor in speeds if a <= moment < b), 1.0)


def plan(pieces, sources, look, rate: int, shortest: float = 0.1) -> list[Seg]:
    """``pieces``: o que fica, já limpo. ``sources``: com ``offset`` e ``seconds`` de cada vídeo."""
    result: list[Seg] = []
    step = 1.0 / rate
    switches = sorted(set(look.zoom_points)) if look.zoom else []
    zoomed, ended = False, None
    for start, end in pieces:
        for index, source in enumerate(sources):
            begin = max(start, source.offset)
            stop = min(end, source.offset + source.seconds)
            if stop - begin < shortest - 1e-6:
                continue
            cut = ended is None or abs(begin - ended[0]) > 1e-3 or index != ended[1]
            if look.zoom and cut and result:
                zoomed = not zoomed
            ended = (stop, index)
            holds = sorted((t, s) for t, s in look.holds if begin - 1e-6 <= t < stop - 1e-6)
            points = {begin, stop}
            for a, b, _ in look.speeds:
                points.update(p for p in (a, b) if begin + 1.5 * step < p < stop - 1.5 * step)
            points.update(p for p in switches if begin + 1.0 < p < stop - 1.0)
            points.update(t for t, _ in holds if begin + 1.5 * step < t < stop - 1.5 * step)
            mirrored = [(a, b) for a, b in look.backwards if a < stop - step and b > begin + step]
            for a, b in mirrored:  # um pedaço invertido fica inteiro: nada o divide por dentro
                points = {p for p in points if not a + step < p < b - step}
                points.update(p for p in (a, b) if begin + 1.5 * step < p < stop - 1.5 * step)
            marks = sorted(points)
            for a, b in zip(marks, marks[1:]):
                if a in switches and a != begin and look.zoom:
                    zoomed = not zoomed
                for t, seconds in holds:
                    if a - 1.5 * step <= t < a + 1.5 * step or (a == marks[0] and t <= a + 1.5 * step):
                        holds = [item for item in holds if item != (t, seconds)]
                        local = a - source.offset
                        result.append(Seg(index, local, local, a, 1.0, max(1, round(seconds * rate)), True, cut, zoomed))
                        cut = False
                speed = look.speed * speed_at(look.speeds, (a + b) / 2)
                result.append(Seg(index, a - source.offset, b - source.offset, a, speed,
                                  max(1, round((b - a) / speed * rate)), False, cut, zoomed,
                                  any(first - step <= a and b <= last + step for first, last in mirrored)))
                cut = False
            for t, seconds in holds:  # no finzinho do pedaço
                local = t - source.offset
                result.append(Seg(index, local, local, t, 1.0, max(1, round(seconds * rate)), True, False, zoomed))
    return result


def total(segs) -> int:
    return sum(seg.frames for seg in segs)


def frame_of(segs, moment: float, rate: int) -> int:
    """Quadro do vídeo pronto que corresponde a um ponto do original."""
    before = 0
    for seg in segs:
        if not seg.hold:
            length = seg.end - seg.start
            if moment < seg.at:
                return before
            if moment <= seg.at + length:
                return before + min(seg.frames, round((moment - seg.at) / seg.speed * rate))
        elif moment <= seg.at:
            return before
        before += seg.frames
    return before


def moment_of(segs, final: float, rate: int) -> float:
    """O ponto do original que aparece neste segundo do vídeo pronto."""
    left = max(0.0, final) * rate
    for seg in segs:
        if left < seg.frames or seg is segs[-1]:
            if seg.hold:
                return seg.at
            return seg.at + min(seg.end - seg.start, left * seg.speed / rate)
        left -= seg.frames
    return 0.0


def tempo(speed: float) -> str:
    """Filtro que muda a velocidade do som sem mudar o tom."""
    steps = []
    while speed > 2.0 + 1e-9:
        steps.append("atempo=2.0")
        speed /= 2
    while speed < 0.5 - 1e-9:
        steps.append("atempo=0.5")
        speed *= 2
    if abs(speed - 1) > 1e-9:
        steps.append(f"atempo={speed:.6g}")
    return ",".join(steps)
