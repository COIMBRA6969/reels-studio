"""Juntar vídeos e fazer a passagem entre eles. Só contas e filtros do FFmpeg, sem janela.

Os vídeos juntados formam uma linha do tempo só, um depois do outro: os pedaços do "Cortar vídeo" são
medidos nela. Nada é convertido antes; cada pedaço é lido direto do arquivo dele na hora de salvar.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

MAX_VIDEOS = 10
TRANSITIONS = {"seca": "Seca", "suave": "Suave", "escurecer": "Escurecer", "clarear": "Clarear",
               "deslizar": "Deslizar", "zoom": "Zoom"}
XFADE = {"suave": "fade", "deslizar": "slideleft", "zoom": "zoomin"}  # precisam das duas imagens juntas
DIP = {"escurecer": "black", "clarear": "white"}  # saem por uma cor e voltam
SECONDS = 0.6  # duração da passagem


@dataclass(frozen=True)
class Source:
    path: Path
    facts: dict
    offset: float  # onde começa na linha do tempo
    seconds: float
    size: tuple  # largura e altura já em pé


def timeline(paths, facts_of, size_of) -> list[Source]:
    result, offset = [], 0.0
    for path in paths:
        path = Path(path)
        facts = facts_of(path)
        result.append(Source(path, facts, offset, facts["seconds"], size_of(facts["video"])))
        offset += facts["seconds"]
    return result


def locate(sources, moment: float) -> tuple[int, float]:
    """Em qual vídeo está este momento, e em que ponto dele."""
    for index, source in enumerate(sources):
        if moment < source.offset + source.seconds or index == len(sources) - 1:
            return index, min(max(0.0, moment - source.offset), source.seconds)
    raise ValueError("Sem vídeos.")


def segments(pieces, sources, shortest: float) -> list[tuple[int, float, float]]:
    """(vídeo, começo, fim) de cada pedaço; um pedaço que atravessa dois vídeos vira dois."""
    result = []
    for start, end in pieces:
        for index, source in enumerate(sources):
            begin = max(start, source.offset)
            stop = min(end, source.offset + source.seconds)
            if stop - begin >= shortest - 1e-6:
                result.append((index, begin - source.offset, stop - source.offset))
    return result


def overlap(transition: str, counts, rate: int, index: int, cuts=None) -> int:
    """Quadros que a passagem ocupa no começo do trecho ``index`` (0 = corte seco).

    ``cuts``: quais trechos começam num corte de verdade (os outros só mudam de velocidade ou zoom).
    """
    if transition == "seca" or index <= 0 or (cuts is not None and not cuts[index]):
        return 0
    return max(0, min(round(SECONDS * rate), counts[index - 1] // 2, counts[index] // 2))


def dip_chain(transition: str, counts, rate: int, index: int, cuts=None) -> str:
    """Escurecer e Clarear: metade no fim de um pedaço, metade no começo do outro."""
    color = DIP.get(transition)
    if not color:
        return ""
    steps = ""
    half = overlap(transition, counts, rate, index, cuts) // 2
    if half:
        steps += f",fade=t=in:s=0:n={half}:color={color}"
    if index + 1 < len(counts):
        half = overlap(transition, counts, rate, index + 1, cuts) // 2
        if half:
            steps += f",fade=t=out:s={counts[index] - half}:n={half}:color={color}"
    return steps


def sound_fades(transition: str, counts, rate: int, index: int, cuts=None) -> tuple[float, float]:
    """Segundos de volume subindo no começo e descendo no fim do pedaço, para não estalar."""
    def one(at):
        frames = overlap(transition, counts, rate, at, cuts) if 0 < at < len(counts) else 0
        return max(0.01, frames / rate / 3)

    return one(index), one(index + 1)


def fit_filters(size: tuple, out: tuple, turns: int, flip: bool, mode: str, tag: str, turn_names: dict) -> list[str]:
    """Leva um vídeo de outro tamanho para o quadro do vídeo pronto (``out``)."""
    parts = []
    if turns:
        parts.append(turn_names[turns])
    if flip:
        parts.append("hflip")
    width, height = size[::-1] if turns % 2 else size
    wide, tall = out
    if abs(width * tall / (height * wide) - 1) < .01:
        parts.append(f"scale={wide}:{tall},setsar=1")
    elif mode == "cover":
        parts.append(f"scale={wide}:{tall}:force_original_aspect_ratio=increase,crop={wide}:{tall},setsar=1")
    else:
        small = f"{max(16, wide // 16 * 2)}:{max(16, tall // 16 * 2)}"
        scale = min(wide / width, tall / height)
        inner = max(2, int(width * scale) // 2 * 2), max(2, int(height * scale) // 2 * 2)
        parts.append(f"split[back{tag}][front{tag}];[back{tag}]scale={small}:force_original_aspect_ratio=increase,"
                     f"crop={small},gblur=sigma=3,scale={wide}:{tall}:flags=bilinear,setsar=1[blurred{tag}];"
                     f"[front{tag}]scale={inner[0]}:{inner[1]},setsar=1[scene{tag}];"
                     f"[blurred{tag}][scene{tag}]overlay={(wide - inner[0]) // 4 * 2}:{(tall - inner[1]) // 4 * 2},"
                     "format=yuv420p")
    return parts
