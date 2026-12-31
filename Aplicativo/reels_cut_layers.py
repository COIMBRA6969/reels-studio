"""O que vai por cima do vídeo cortado: legenda da fala, figurinhas e "Esconder". Sem janela.

A legenda guarda os tempos do vídeo ORIGINAL (a linha do tempo dos vídeos juntados). Na hora de mostrar ou
salvar, eles são levados para o vídeo pronto; por isso continuam certos se a pessoa cortar ou mudar a
velocidade depois. No vídeo salvo a legenda inteira é uma faixa só de imagens, mesmo com centenas de frases.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from PIL import Image

import reels_photo_edit
import reels_stickers as stickers

PHRASE_WORDS, PHRASE_LETTERS = 6, 32
GAP = 0.6  # pausa que sempre começa outra frase


@dataclass(frozen=True)
class Phrase:
    start: float  # tempos do vídeo original
    end: float
    text: str
    words: tuple = ()  # ((início, fim, palavra), …); vazio depois que a pessoa corrige o texto


@dataclass(frozen=True)
class Style:
    """Vale para a legenda inteira."""
    font: str = "Arial"
    size: int = 7
    color: str = "#ffffff"
    look: str = "contorno"
    x: float = .5
    y: float = .78


def group(words, borders=()) -> list[Phrase]:
    """Junta palavras em frases curtas. ``borders``: pontos onde o vídeo foi cortado ou juntado."""
    phrases, current = [], []

    def close():
        if current:
            phrases.append(Phrase(current[0][0], current[-1][1], " ".join(w[2] for w in current), tuple(current)))
            current.clear()

    for start, end, word in words:
        word = " ".join(str(word).split())
        if not word:
            continue
        if current and (start - current[-1][1] > GAP or len(current) >= PHRASE_WORDS
                        or sum(len(w[2]) + 1 for w in current) + len(word) > PHRASE_LETTERS
                        or any(current[-1][0] < point <= start + 0.05 for point in borders)):
            close()
        current.append((round(float(start), 3), round(float(max(end, start + 0.05)), 3), word))
        if word[-1] in ".?!…" or word[-1] in ",;:" and len(current) >= 3:
            close()
    close()
    # A frase fica um pouco mais na tela, sem atropelar a seguinte.
    for index, phrase in enumerate(phrases):
        after = phrases[index + 1].start if index + 1 < len(phrases) else phrase.end + 1
        end = min(after, max(phrase.end + 0.3, phrase.start + 0.7))
        phrases[index] = Phrase(phrase.start, round(max(end, phrase.start + 0.1), 3), phrase.text, phrase.words)
    return phrases


def events(phrases, pieces, frame_of) -> list[tuple[int, int, str]]:
    """(primeiro quadro, quadro em que some, texto) no vídeo pronto.

    ``pieces``: o que fica, na linha do tempo original. ``frame_of``: de um ponto do original para o quadro.
    """
    result = []
    for start, end in pieces:
        low, high = frame_of(start), frame_of(end)
        for number, phrase in enumerate(phrases):
            if phrase.end <= start or phrase.start >= end:
                continue
            first, last, text = max(phrase.start, start), min(phrase.end, end), phrase.text
            if phrase.words:  # só as palavras que ficaram
                kept = [w for w in phrase.words if start <= (w[0] + w[1]) / 2 < end]
                if not kept:
                    continue
                if len(kept) < len(phrase.words):
                    text = " ".join(w[2] for w in kept)
                    first, last = max(start, kept[0][0]), min(end, max(kept[-1][1] + 0.2, kept[0][0] + 0.4))
            elif last - first < min(0.2, phrase.end - phrase.start):
                continue
            a, b = max(low, frame_of(first)), min(high, frame_of(last))
            if b <= a or not text.strip():
                continue
            if result and result[-1][3] == number and result[-1][2] == text and a - result[-1][1] <= 1:
                result[-1][1] = b
            else:
                if result and a < result[-1][1]:
                    result[-1][1] = a
                result.append([a, b, text, number])
    return [(a, b, text) for a, b, text, _ in result if b > a]


def written(text: str, style: Style, size: tuple[int, int]) -> Image.Image:
    """A frase sozinha, em fundo transparente, do tamanho do quadro."""
    words = reels_photo_edit.Text(content=text, x=style.x, y=style.y, size=style.size, font=style.font,
                                  color=style.color, look=style.look)
    return reels_photo_edit.write_text(Image.new("RGBA", size, (0, 0, 0, 0)), words)


_cached = lru_cache(maxsize=3)(written)  # a prévia repete a mesma frase em muitos quadros


def over(image: Image.Image, text: str, style: Style) -> Image.Image:
    layer = _cached(text, style, image.size)
    image = image.copy()
    image.paste(layer, (0, 0), layer)
    return image


def track(folder, found, style: Style, size: tuple[int, int], rate: int, offset: int, total: int):
    """Grava a faixa da legenda deste arquivo. Devolve (lista para o FFmpeg, x, y) ou None.

    ``offset`` e ``total``: em quadros, onde o arquivo começa no vídeo inteiro (para salvar em partes).
    """
    wanted = [(max(0, a - offset), min(total, b - offset), text) for a, b, text in found]
    wanted = [item for item in wanted if item[1] > item[0]]
    if not wanted:
        return None
    drawn: dict = {}
    for _a, _b, text in wanted:
        if text not in drawn:
            layer = written(text, style, size)
            box = layer.getbbox() or (0, 0, 2, 2)
            drawn[text] = (box, layer.crop(box))
    left = min(box[0] for box, _ in drawn.values()) // 2 * 2
    top = min(box[1] for box, _ in drawn.values()) // 2 * 2
    wide = max(box[2] for box, _ in drawn.values()) - left
    high = max(box[3] for box, _ in drawn.values()) - top
    wide, high = wide + wide % 2, high + high % 2
    names = {}
    Image.new("RGBA", (wide, high), (0, 0, 0, 0)).save(folder / "l0.png", compress_level=1)
    for number, (text, (box, part)) in enumerate(drawn.items(), 1):
        band = Image.new("RGBA", (wide, high), (0, 0, 0, 0))
        band.paste(part, (box[0] - left, box[1] - top))
        band.save(folder / f"l{number}.png", compress_level=1)
        names[text] = f"l{number}.png"
    lines, now = ["ffconcat version 1.0"], 0

    def show(name, frames):
        lines.extend((f"file '{name}'", "option framerate 1000", f"duration {frames / rate:.6f}"))

    for a, b, text in wanted:
        if a > now:
            show("l0.png", a - now)
        show(names[text], b - max(a, now))
        now = b
    show("l0.png", 1)
    (folder / "legenda.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return "legenda.txt", left, top


# ---------------------------------------------------------------- figurinhas
def sticker_graph(items, size: tuple[int, int], folder, now: str, number: int, rate: int, offset: float,
                  seconds: float):
    """Filtros que colam as figurinhas no quadro ``now``. Devolve (entradas, filtros, saída, próximo número)."""
    inputs, chains = [], []
    step = 1.0 / rate

    def when(item, spare):
        """``spare`` segundos a mais dos dois lados."""
        begin = item.start - offset - spare
        end = item.end - offset + spare
        if end <= 0 or begin >= seconds:
            return None
        return f"gte(t,{max(-1.0, begin):.4f})*lt(t,{end:.4f})"

    for index, item in enumerate(items):
        if item.kind != "esconder":
            continue
        # Um quadro de folga: nenhum quadro do tempo escolhido pode ficar descoberto.
        enable = when(item, 1.001 * step)
        box = stickers.box_of(item, size)
        wide, high = box[2] - box[0], box[3] - box[1]
        if not enable or wide < 2 or high < 2:
            continue
        cell = stickers.cells(box)
        chains.append(f"{now}scale=in_color_matrix=bt709:in_range=tv:out_range=pc:flags=accurate_rnd+full_chroma_int,"
                      f"format=gbrp,split[whole{index}][part{index}]")
        chains.append(f"[part{index}]crop={wide}:{high}:{box[0]}:{box[1]}:exact=1,"
                      f"scale={max(1, wide // cell)}:{max(1, high // cell)}:flags=area,"
                      f"scale={wide}:{high}:flags=neighbor[mosaic{index}]")
        chains.append(f"[whole{index}][mosaic{index}]overlay={box[0]}:{box[1]}:format=gbrp:enable='{enable}',"
                      "scale=out_color_matrix=bt709:out_range=tv:flags=accurate_rnd+full_chroma_int,format=yuv420p,"
                      f"setparams=range=limited:color_primaries=bt709:color_trc=bt709:colorspace=bt709[hid{index}]")
        now = f"[hid{index}]"
    for index, item in enumerate(items):
        if item.kind == "esconder":
            continue
        enable = when(item, 0.0)
        if not enable:
            continue
        image = stickers.drawn(item.kind, item.content, item.color, item.turn, stickers.side_of(item, size))
        left, top = round(item.x * size[0] - image.width / 2), round(item.y * size[1] - image.height / 2)
        sheet = Image.new("RGBA", (image.width + 2, image.height + 2), (0, 0, 0, 0))
        sheet.paste(image, (left % 2, top % 2))  # posição sempre par, sem deslocar o desenho
        picture = folder / f"figura{index}.png"
        sheet.save(picture, compress_level=1)
        inputs += ["-i", str(picture)]
        chains.append(f"[{number}:v:0]scale=out_color_matrix=bt709:out_range=tv,format=yuva420p[sticker{index}]")
        chains.append(f"{now}[sticker{index}]overlay={left - left % 2}:{top - top % 2}:enable='{enable}',"
                      f"format=yuv420p[stuck{index}]")
        now, number = f"[stuck{index}]", number + 1
    return inputs, chains, now, number
