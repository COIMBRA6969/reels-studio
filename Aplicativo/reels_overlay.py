"""Figurinhas e logo coladas num vídeo pronto. Só motor, sem janela.

O vídeo original nunca é mudado aqui: sai um arquivo novo, do mesmo tamanho e com o mesmo som.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
import subprocess
import tempfile

from PIL import Image, ImageChops, ImageFilter

import reels_prefs
import reels_stickers
from reels_stickers import Sticker

CORNERS = {"direita": "Em cima, à direita", "esquerda": "Em cima, à esquerda",
           "baixo_direita": "Embaixo, à direita", "baixo_esquerda": "Embaixo, à esquerda"}
LOGO_SIZE = 18  # % do lado menor
QUIET = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def facts(root: Path, video: Path) -> tuple[int, int, float]:
    """Largura, altura e segundos."""
    probe = Path(root) / "Ferramentas" / "ffmpeg" / "ffprobe.exe"
    done = subprocess.run([str(probe), "-v", "error", "-select_streams", "V:0", "-show_entries",
                           "stream=width,height:format=duration", "-of", "json", str(video)],
                          capture_output=True, check=True, timeout=60, creationflags=QUIET)
    data = json.loads(done.stdout)
    stream = data["streams"][0]
    return stream["width"], stream["height"], float(data["format"]["duration"])


def frame(root: Path, video: Path, moment: float, height: int) -> Image.Image:
    """Um quadro do vídeo, para a janela mostrar."""
    from io import BytesIO

    tool = Path(root) / "Ferramentas" / "ffmpeg" / "ffmpeg.exe"
    done = subprocess.run([str(tool), "-v", "error", "-nostdin", "-ss", f"{max(0, moment):.3f}", "-i", str(video),
                           "-frames:v", "1", "-vf", f"scale=-2:{height}", "-c:v", "png", "-f", "image2pipe", "-"],
                          capture_output=True, check=True, timeout=60, creationflags=QUIET)
    with Image.open(BytesIO(done.stdout)) as image:
        return image.convert("RGB")


def logo_sticker(path: Path, corner: str, size: tuple[int, int]) -> Sticker:
    """A logo no canto escolhido, longe das bordas e dos botões das redes."""
    base = Sticker(kind="imagem", content=str(path), size=LOGO_SIZE, start=0.0, end=1e9)
    wide, high = reels_stickers.drawn("imagem", str(path), base.color, 0, reels_stickers.side_of(base, size)).size
    side, top = .045 * size[0], (.20 if corner.startswith("baixo") else .06) * size[1]
    x = side + wide / 2 if "esquerda" in corner else size[0] - side - wide / 2
    y = size[1] - top - high / 2 if corner.startswith("baixo") else top + high / 2
    return Sticker(kind="imagem", content=str(path), size=LOGO_SIZE, start=0.0, end=1e9,
                   x=x / size[0], y=y / size[1])


def apply(root: Path, video: Path, stickers, output: Path) -> Path:
    """Grava `output` com as figurinhas. Falha sem deixar arquivo pela metade."""
    video, output = Path(video), Path(output)
    width, height, seconds = facts(root, video)
    scratch = Path(root) / "Temp"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="figurinhas_", dir=scratch) as work:
        folder = Path(work)
        inputs, steps, last = ["-i", str(video)], [], "0:v:0"

        def when(start: float, end: float) -> str:
            if start <= 0 and end >= seconds - .05:
                return ""
            return f":enable='gte(t,{max(0, start):.3f})*lt(t,{end:.3f})'"

        for number, item in enumerate(stickers):
            if item.kind != "esconder":
                continue
            left, top, right, bottom = reels_stickers.box_of(item, (width, height))
            left, top = left // 2 * 2, top // 2 * 2
            wide, high = (right - left) // 2 * 2, (bottom - top) // 2 * 2
            if wide < 4 or high < 4:
                continue
            cell = reels_stickers.cells((left, top, right, bottom))
            steps.append(f"[{last}]split[a{number}][b{number}];[b{number}]crop={wide}:{high}:{left}:{top},"
                         f"scale={max(1, wide // cell)}:{max(1, high // cell)}:flags=area,"
                         f"scale={wide}:{high}:flags=neighbor[c{number}];"
                         f"[a{number}][c{number}]overlay={left}:{top}{when(item.start, item.end)}[h{number}]")
            last = f"h{number}"
        groups: dict[tuple[float, float], list] = {}
        for item in stickers:
            if item.kind != "esconder":
                groups.setdefault((item.start, item.end), []).append(item)
        for number, ((start, end), items) in enumerate(groups.items(), start=1):
            picture = folder / f"camada_{number}.png"
            reels_stickers.layer(items, (width, height)).save(picture)
            inputs += ["-i", str(picture)]
            steps.append(f"[{number}:v]scale=out_color_matrix=bt709:out_range=tv,format=yuva420p[s{number}];"
                         f"[{last}][s{number}]overlay=0:0:format=yuv420{when(start, end)}[g{number}]")
            last = f"g{number}"
        if not steps:
            raise ValueError("Coloque pelo menos uma figurinha.")
        steps.append(f"[{last}]format=yuv420p[v]")
        made = folder / "pronto.mp4"
        tool = Path(root) / "Ferramentas" / "ffmpeg" / "ffmpeg.exe"
        done = subprocess.run(
            [str(tool), "-v", "error", "-nostdin", "-y", *inputs, "-filter_complex", ";".join(steps),
             "-map", "[v]", "-map", "0:a?", "-c:v", "libx264", "-preset", "fast", "-crf", "18", "-threads", "4",
             "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
             "-c:a", "copy", "-movflags", "+faststart", str(made)],
            capture_output=True, encoding="utf-8", errors="replace", cwd=folder, timeout=3600,
            creationflags=QUIET | getattr(subprocess, "IDLE_PRIORITY_CLASS" if reels_prefs.light(root)
                                          else "BELOW_NORMAL_PRIORITY_CLASS", 0))
        if done.returncode or not made.is_file() or abs(facts(root, made)[2] - seconds) > .25:
            raise RuntimeError("Não consegui colar as figurinhas. " + done.stderr[-600:])
        made.replace(output)
    return output


def _letters(part: Image.Image) -> float:
    """Quanto do pedaço parece letra de legenda: ponto claro (ou amarelo) colado num contorno escuro."""
    red, green, blue = part.split()
    white = ImageChops.darker(ImageChops.darker(red, green), blue).point(lambda v: 255 if v > 205 else 0)
    yellow = ImageChops.darker(ImageChops.darker(red.point(lambda v: 255 if v > 205 else 0),
                                                 green.point(lambda v: 255 if v > 170 else 0)),
                               blue.point(lambda v: 255 if v < 140 else 0))
    dark = ImageChops.lighter(ImageChops.lighter(red, green), blue).point(lambda v: 255 if v < 55 else 0)
    near = ImageChops.darker(ImageChops.lighter(white, yellow), dark.filter(ImageFilter.MaxFilter(5)))
    return near.histogram()[255] / max(1, part.width * part.height)


def covered_caption(root: Path, video: Path, stickers) -> float | None:
    """Primeiro segundo em que uma figurinha parece estar em cima de uma legenda; None se nenhuma.

    É uma estimativa pelo desenho das letras (claras com contorno escuro), feita a cada meio segundo.
    """
    width, height, seconds = facts(root, video)
    size = (540, max(2, round(540 * height / width / 2) * 2))
    tool = Path(root) / "Ferramentas" / "ffmpeg" / "ffmpeg.exe"
    reader = subprocess.Popen([str(tool), "-v", "error", "-nostdin", "-i", str(video), "-vf",
                               f"fps=2,scale={size[0]}:{size[1]}", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"],
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=QUIET)
    length = size[0] * size[1] * 3
    try:
        for number in range(math.ceil(seconds * 2) + 2):
            data = reader.stdout.read(length)
            if len(data) < length:
                return None
            moment, image = number / 2, Image.frombytes("RGB", size, data)
            for item in stickers:
                if reels_stickers.visible(item, moment):
                    box = reels_stickers.box_of(item, size)
                    if box[2] - box[0] > 4 and box[3] - box[1] > 4 and _letters(image.crop(box)) > .012:
                        return moment
        return None
    finally:
        reader.kill()
        reader.communicate()
