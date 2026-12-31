"""Vídeo na telinha: outro vídeo por cima do vídeo.

Na prévia ele anda com quadros pequenos tirados uma vez só (10 por segundo); no vídeo salvo entra o arquivo original.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path

from PIL import Image

MOST = 3
PROXY_RATE, PROXY_WIDE, PROXY_SECONDS = 10, 480, 120


@dataclass(frozen=True)
class Inset:
    """Os tempos são os do vídeo pronto; posição e tamanho, em partes da imagem."""
    path: str
    start: float = 0.0
    end: float = 5.0
    x: float = .72
    y: float = .22
    size: int = 45  # largura, em % do lado menor do vídeo
    sound: bool = True
    wide: int = 16
    high: int = 9
    audio: bool = True  # o arquivo tem som


def box_of(item: Inset, out: tuple[int, int]) -> tuple[int, int, int, int]:
    """(esquerda, topo, largura, altura) no quadro pronto, sempre par."""
    wide = max(16, round(min(out) * item.size / 100 / 2) * 2)
    high = max(16, round(wide * item.high / item.wide / 2) * 2)
    return round((item.x * out[0] - wide / 2) / 2) * 2, round((item.y * out[1] - high / 2) / 2) * 2, wide, high


def visible(item: Inset, moment: float) -> bool:
    return item.start <= moment < item.end


def proxy_folder(root: Path, path: str) -> Path:
    info = Path(path).stat()
    key = hashlib.sha1(f"{path}|{info.st_size}|{info.st_mtime_ns}".encode()).hexdigest()[:12]
    return Path(root) / "Temp" / f"tela_{key}"


def make_proxy(root: Path, path: str, run) -> Path:
    """``run(args)`` roda o FFmpeg."""
    folder = proxy_folder(root, path)
    if not (folder / "pronto").is_file():
        folder.mkdir(parents=True, exist_ok=True)
        run(["-y", "-t", str(PROXY_SECONDS), "-i", path, "-map", "0:V:0", "-vf",
             f"fps={PROXY_RATE}:start_time=0,scale={PROXY_WIDE}:-2", "-q:v", "4", str(folder / "f%05d.jpg")])
        (folder / "pronto").write_text("", encoding="ascii")
    return folder


def paste(image: Image.Image, item: Inset, moment: float, folder: Path, cache: dict) -> None:
    """Cola na prévia o quadro da telinha daquele momento."""
    left, top, wide, high = box_of(item, image.size)
    number = max(1, int(max(0.0, moment - item.start) * PROXY_RATE) + 1)
    picture = folder / f"f{number:05d}.jpg"
    while number > 1 and not picture.is_file():
        number -= 1
        picture = folder / f"f{number:05d}.jpg"
    key = str(picture), wide, high
    found = cache.get(item.path)
    if found is None or found[0] != key:
        try:
            with Image.open(picture) as opened:
                found = key, opened.convert("RGB").resize((wide, high), Image.Resampling.BILINEAR)
        except OSError:
            return
        cache[item.path] = found
    image.paste(found[1], (left, top))


def graph(items, out, inputs_from: int, now: str, rate: int, offset: float, seconds: float, colour):
    """Filtros das telinhas. Devolve (entradas, filtros, saída, próximo número, trilhas de som).

    ``colour(caminho)``: a conversão de cor daquele arquivo.
    """
    inputs, chains, sounds, number = [], [], [], inputs_from
    for index, item in enumerate(items):
        begin, end = max(0.0, item.start - offset), min(seconds, item.end - offset)
        if end - begin < 1 / rate:
            continue
        skip = max(0.0, offset - item.start)
        left, top, wide, high = box_of(item, out)
        inputs += ["-ss", f"{skip:.4f}", "-t", f"{end - begin + .3:.4f}", "-i", item.path]
        chains.append(f"[{number}:V:0]{colour(item.path)},fps={rate}:start_time=0,scale={wide}:{high},setsar=1,format=yuv420p,"
                      f"setpts=PTS-STARTPTS+{round(begin * rate)}/({rate}*TB)[tela{index}]")
        first, last = round(begin * rate), round(end * rate)
        chains.append(f"{now}[tela{index}]overlay={left}:{top}:eof_action=repeat:enable='gte(t,{(first - .5) / rate:.4f})*"
                      f"lt(t,{(last - .5) / rate:.4f})',format=yuv420p[comtela{index}]")
        now = f"[comtela{index}]"
        if item.sound and item.audio:
            chains.append(f"[{number}:a:0]aresample=48000:async=1:first_pts=0,aformat=channel_layouts=stereo,"
                          f"atrim=end={end - begin:.4f},adelay={round(begin * 1000)}:all=1[somtela{index}]")
            sounds.append(f"[somtela{index}]")
        number += 1
    return inputs, chains, now, number, sounds
