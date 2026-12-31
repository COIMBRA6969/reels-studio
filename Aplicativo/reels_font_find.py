"""Acha a letra usada numa foto: lê as palavras (leitor do Windows), compara o desenho com um catálogo de letras livres
do Google Fonts e baixa a escolhida. Só o nome da letra vai para a internet; a foto não sai do computador.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import io
import json
import math
from pathlib import Path
import re
import subprocess
import tempfile
from urllib.parse import quote_plus
from urllib.request import Request, urlopen
import zipfile

import numpy as np
from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
SAMPLES = HERE.parent / "Modelos" / "letras" / "amostras.zip"
WEIGHTS = {400: "", 700: "negrito", 900: "grossa"}


class FontError(RuntimeError):
    """Mensagem pronta para a pessoa."""


@dataclass(frozen=True)
class Word:
    text: str
    box: tuple  # pixels
    line: int = 0


@dataclass(frozen=True)
class Match:
    family: str
    weight: int
    score: float  # 0 a 1
    file: str

    @property
    def name(self) -> str:
        return f"{self.family} {WEIGHTS.get(self.weight, '')}".strip()


def read_words(image: Image.Image) -> list[Word]:
    """Palavras da foto. Fotos pequenas são ampliadas: o leitor erra com letra miúda."""
    scale = min(3.0, max(1.0, 1600 / max(image.size)), 6000 / max(image.size))
    found: list[Word] = []
    with tempfile.TemporaryDirectory(prefix="reels_ler_") as folder:
        path = Path(folder) / "foto.png"
        image.convert("RGB").resize((round(image.width * scale), round(image.height * scale)), Image.Resampling.LANCZOS).save(path, compress_level=1)
        try:
            done = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(HERE / "reels_ler_texto.ps1"), str(path)],
                                  capture_output=True, timeout=60, creationflags=subprocess.CREATE_NO_WINDOW)
            data = json.loads(done.stdout.decode("utf-8", "replace").strip() or "{}")
        except (OSError, ValueError, subprocess.TimeoutExpired) as error:
            raise FontError("O leitor de texto do Windows não respondeu. Tente de novo.") from error
    if "linhas" not in data:
        raise FontError("Este Windows está sem o leitor de texto. Dá para ligar em Configurações do Windows, Idioma, Português.")
    for number, line in enumerate(data["linhas"]):
        for word in line if isinstance(line, list) else [line]:
            found.append(Word(word["t"], tuple(value / scale for value in word["c"]), number))
    return found


@lru_cache(maxsize=1)
def catalog() -> dict:
    """arquivo -> (família, peso, tipo)"""
    try:
        with zipfile.ZipFile(SAMPLES) as pack:
            return json.loads(pack.read("nomes.json").decode("utf-8"))
    except (OSError, KeyError, ValueError, zipfile.BadZipFile) as error:
        raise FontError("O catálogo de letras não está instalado. Instale o Reels Studio de novo.") from error


@lru_cache(maxsize=1)
def _pack() -> dict[str, bytes]:
    with zipfile.ZipFile(SAMPLES) as pack:
        return {name: pack.read(name) for name in pack.namelist() if name.endswith(".ttf")}


def free() -> None:
    _pack.cache_clear()


def sample(file: str, size: int):
    return ImageFont.truetype(io.BytesIO(_pack()[file]), size)


def _otsu(values: np.ndarray) -> int:
    count = np.bincount(values.ravel(), minlength=256).astype(float)
    total, below = count.cumsum(), (count * np.arange(256)).cumsum()
    with np.errstate(divide="ignore", invalid="ignore"):
        spread = (below[-1] * total / total[-1] - below) ** 2 / (total * (total[-1] - total))
    return int(np.nanargmax(np.where(np.isfinite(spread), spread, 0)))


def masks(image: Image.Image, box) -> list[tuple[np.ndarray, tuple[int, int, int]]]:
    """Recortes possíveis das letras (verdadeiro = tinta) com a cor delas: claras, escuras e pela distância da cor do fundo."""
    left, top, right, down = box
    pad = (down - top) * .12
    area = image.convert("RGB").crop((max(0, round(left - pad)), max(0, round(top - pad)), min(image.width, round(right + pad)), min(image.height, round(down + pad))))
    if area.height < 90:
        area = area.resize((round(area.width * 90 / area.height), 90), Image.Resampling.BICUBIC)
    pixels = np.asarray(area, dtype=np.float32)
    grey = np.asarray(area.convert("L"))
    border = np.concatenate([pixels[:2].reshape(-1, 3), pixels[-2:].reshape(-1, 3), pixels[:, :2].reshape(-1, 3), pixels[:, -2:].reshape(-1, 3)])
    away = np.clip(np.abs(pixels - np.median(border, axis=0)).max(axis=2), 0, 255).astype(np.uint8)
    cut = _otsu(grey)
    found = []
    high, low = np.percentile(grey, 97), np.percentile(grey, 3)
    choices = [away > _otsu(away), grey > cut, grey <= cut]
    if grey.std() > 25:  # fundo bagunçado: só o bem claro ou o bem escuro é letra
        choices += [grey > high - 28, grey < low + 28]
    for ink in choices:
        if .04 < ink.mean() < .8:
            ink = _clean(ink)
            rows, columns = np.where(ink.mean(axis=1) > .01)[0], np.where(ink.mean(axis=0) > .01)[0]
            if len(rows) > 8 and len(columns) > 4:
                tight = ink[rows[0]:rows[-1] + 1, columns[0]:columns[-1] + 1]
                found.append((tight, tuple(int(value) for value in np.median(pixels[ink], axis=0))))
    return found


def _clean(ink: np.ndarray) -> np.ndarray:
    """Tira sujeira do fundo: manchas bem menores que as letras. Pingos e acentos (perto e acima das letras) ficam."""
    by = max(1, round(ink.shape[0] / 60))
    small = ink[::by, ::by]
    left, parts = small.copy(), []
    for row, column in zip(*np.where(small)):
        if not left[row, column]:
            continue
        left[row, column], line, cells = False, [(row, column)], []
        while line:
            y, x = line.pop()
            cells.append((y, x))
            for ny in range(max(0, y - 1), min(left.shape[0], y + 2)):
                for nx in range(max(0, x - 1), min(left.shape[1], x + 2)):
                    if left[ny, nx]:
                        left[ny, nx] = False
                        line.append((ny, nx))
        parts.append(cells)
    if not parts:
        return ink
    tall = max(max(cell[0] for cell in cells) - min(cell[0] for cell in cells) + 1 for cells in parts)
    keep = np.zeros_like(small)
    for cells in parts:
        height = max(cell[0] for cell in cells) - min(cell[0] for cell in cells) + 1
        if height > tall * .3 or len(cells) > tall * tall * .012 and height > tall * .08:
            keep[tuple(zip(*cells))] = True
    keep = np.repeat(np.repeat(keep, by, axis=0), by, axis=1)[:ink.shape[0], :ink.shape[1]]
    return ink & keep


def _shape(ink: np.ndarray, high: int, wide: int) -> np.ndarray:
    return np.asarray(Image.fromarray(ink.astype(np.uint8) * 255).resize((wide, high), Image.Resampling.BOX), dtype=np.float32) / 255


def _drawn(font, text: str):
    left, top, right, down = font.getbbox(text)
    if right - left < 3 or down - top < 3:
        return None
    image = Image.new("L", (right - left, down - top), 0)
    ImageDraw.Draw(image).text((-left, -top), text, font=font, fill=255)
    return image


def _score(wanted: np.ndarray, real: float, image: Image.Image) -> float:
    high, wide = wanted.shape
    mine = np.asarray(image.resize((wide, high), Image.Resampling.BOX), dtype=np.float32) / 255
    same = 2 * np.minimum(wanted, mine).sum() / max(1.0, wanted.sum() + mine.sum())
    thick = abs(math.log(max(.02, float(mine.mean())) / max(.02, float(wanted.mean()))))  # sem isto, letras grossas ganham demais
    return float(same * math.exp(-1.6 * abs(math.log(image.width / image.height / real)) - .5 * thick))


def look_for(image: Image.Image, words: list[Word], amount: int = 8, progress=lambda value: None) -> list[Match]:
    """As letras do catálogo mais parecidas com a das palavras dadas (até 3 delas, as maiores)."""
    words = sorted((word for word in words if re.search(r"\w", word.text)), key=lambda word: -(word.box[3] - word.box[1]) * min(8, len(word.text)))[:3]
    targets = [(word.text, ink) for word in words for ink, _color in masks(image, word.box)]
    if not targets:
        raise FontError("Não consegui separar as letras do fundo. Tente uma foto mais nítida.")
    files, scores = catalog(), {}

    def compare(names, high: int, size: int, begin: float, end: float) -> dict:
        made, ready = {}, []
        for text, ink in targets:
            wide = max(6, min(round(high * ink.shape[1] / ink.shape[0]), high * 9))
            ready.append((text, _shape(ink, high, wide), ink.shape[1] / ink.shape[0]))
        for number, name in enumerate(names):
            try:
                font = sample(name, size)
                best: dict[str, float] = {}
                for text, wanted, real in ready:
                    drawn = _drawn(font, text)
                    if drawn is not None:
                        best[text] = max(best.get(text, 0), _score(wanted, real, drawn))
                made[name] = sum(best.values()) / max(1, len({text for text, _ink in targets}))
            except (OSError, ValueError):
                continue
            if number % 40 == 0:
                progress(begin + (end - begin) * number / len(names))
        return made

    scores = compare(list(files), 26, 40, 0, .7)
    first = sorted(scores, key=scores.get, reverse=True)[:70]
    scores = compare(first, 72, 110, .7, 1)
    found, seen = [], set()
    for name in sorted(scores, key=scores.get, reverse=True):
        family, weight, _kind = files[name]
        if family not in seen:
            seen.add(family)
            found.append(Match(family, weight, scores[name], name))
    return found[:amount]


def color_of(image: Image.Image, word: Word) -> tuple[int, int, int]:
    found = masks(image, word.box)
    return found[0][1] if found else (255, 255, 255)


def download(match: Match, folder: Path) -> str:
    """Baixa a letra inteira (livre, do Google Fonts) para ``folder`` e devolve o nome com que ela aparece no app."""
    import reels_fonts
    target = Path(folder) / match.file
    if not target.is_file():
        try:
            address = f"https://fonts.googleapis.com/css?family={quote_plus(match.family)}:{match.weight}"
            with urlopen(Request(address, headers={"User-Agent": "Wget/1.0"}), timeout=20) as answer:
                css = answer.read(200_000).decode("utf-8", "replace")
            link = re.search(r"src: url\((https://fonts\.gstatic\.com/[^)\s]+)\)", css)
            if link is None:
                raise OSError("sem arquivo")
            with urlopen(Request(link[1], headers={"User-Agent": "Wget/1.0"}), timeout=60) as answer:
                data = answer.read(30 << 20)
            ImageFont.truetype(io.BytesIO(data), 20).getname()
        except (OSError, ValueError) as error:
            raise FontError("Não consegui baixar a letra. Confira a internet e tente de novo.") from error
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_suffix(".parte")
        partial.write_bytes(data)
        partial.replace(target)
    made, _wrong = reels_fonts.bring([target], Path(folder))
    if not made:
        raise FontError("Esta letra não tem os acentos do português. Escolha outra da lista.")
    return made[0]
