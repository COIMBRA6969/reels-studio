"""Efeitos do "Cortar vídeo": fundo verde, zoom nas falas, firmar o tremido, mudar a voz e sons curtos.

Só motor, sem janela. Tudo local: os sons são criados por conta aqui mesmo.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import wave

import numpy as np
from PIL import Image, ImageFilter, ImageOps

import reels_cut_extra as extra

# ---------------------------------------------------------------- fundo verde
BACKGROUNDS = {"cor": "Uma cor", "foto": "Uma foto", "desfocar": "Foto desfocada"}


@dataclass(frozen=True)
class Chroma:
    color: str = "#00c000"  # a cor que sai
    strength: int = 5  # 1 a 10
    kind: str = "cor"  # chave de BACKGROUNDS
    fill: str = "#202030"
    picture: str = ""


def _rgb(color: str) -> tuple[int, int, int]:
    return tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))


def _uv(rgb):
    """Cor sem o brilho, na conta do vídeo HD."""
    r, g, b = (rgb[..., i].astype(np.float32) for i in range(3))
    y = .2126 * r + .7152 * g + .0722 * b
    return (b - y) / 1.8556, (r - y) / 1.5748


def _spill(color: str) -> str | None:
    r, g, b = _rgb(color)
    if g > r and g >= b:
        return "green"
    if b > r and b > g:
        return "blue"
    return None


def _amounts(chroma: Chroma) -> tuple[float, float]:
    return 0.04 + 0.022 * chroma.strength, 0.06


def chroma_filter(chroma: Chroma, size: tuple[int, int], tag: str, folder: Path) -> str:
    """Filtro de um quadro yuv420p para outro, com o fundo trocado. ``tag`` separa os nomes."""
    similarity, blend = _amounts(chroma)
    wide, high = size
    # O FFmpeg mede a cor como num vídeo antigo; a cor é convertida para a conta do HD antes.
    r, g, b = _rgb(chroma.color)
    y = .2126 * r + .7152 * g + .0722 * b
    u, v = (b - y) / 1.8556 * 224 / 255 + 128, (r - y) / 1.5748 * 224 / 255 + 128
    yy = 16 + y * 219 / 255
    key = f"chromakey=color=0x{int(round(yy)):02x}{int(round(u)):02x}{int(round(v)):02x}:yuv=1:" \
          f"similarity={similarity:.3f}:blend={blend}"
    spill = _spill(chroma.color)
    clean = ""
    if spill:  # tira o reflexo da cor do fundo na pessoa
        # A cor do pano não passa da maior das outras duas (assim o amarelo não vira laranja).
        main, other, third = ("g", "r", "b") if spill == "green" else ("b", "r", "g")
        clean = (f",scale=in_color_matrix=bt709:in_range=tv:out_range=pc,format=gbrap,"
                 f"extractplanes=r+g+b+a[r{tag}][g{tag}][b{tag}][a{tag}];"
                 f"[{other}{tag}]split[{other}1{tag}][{other}2{tag}];[{third}{tag}]split[{third}1{tag}][{third}2{tag}];"
                 f"[{other}1{tag}][{third}1{tag}]blend=all_mode=lighten[most{tag}];"
                 f"[{main}{tag}][most{tag}]blend=all_mode=darken[low{tag}];")
        planes = {main: f"low{tag}", other: f"{other}2{tag}", third: f"{third}2{tag}"}
        clean += (f"[{planes['g']}][{planes['b']}][{planes['r']}][a{tag}]mergeplanes=0x00102030:gbrap,"
                  "scale=out_color_matrix=bt709:out_range=tv,format=yuva420p")
    if chroma.kind in ("foto", "desfocar"):
        name = f"fundo_{wide}x{high}.png"
        if not (Path(folder) / name).is_file():
            with Image.open(chroma.picture) as opened:
                picture = ImageOps.fit(ImageOps.exif_transpose(opened).convert("RGB"), size, Image.Resampling.LANCZOS)
            (blurred(picture) if chroma.kind == "desfocar" else picture).save(Path(folder) / name)
        behind = (f"[back{tag}]drawbox=c=black:t=fill[hide{tag}];movie={name},scale={wide}:{high}:"
                  f"out_color_matrix=bt709:out_range=tv,format=yuv420p[photo{tag}];"
                  f"[hide{tag}][photo{tag}]overlay=0:0:eof_action=repeat[bg{tag}]")
    else:
        r, g, b = _rgb(chroma.fill)
        y = .2126 * r + .7152 * g + .0722 * b
        u, v = (b - y) / 1.8556 * 224 / 255 + 128, (r - y) / 1.5748 * 224 / 255 + 128
        behind = (f"[back{tag}]lutyuv=y={16 + y * 219 / 255:.0f}:u={u:.0f}:v={v:.0f}[bg{tag}]")
    return (f"split[back{tag}k][front{tag}k];[front{tag}k]format=yuva420p,{key}{clean}[fg{tag}];"
            + behind.replace(f"[back{tag}]", f"[back{tag}k]")
            + f";[bg{tag}][fg{tag}]overlay=0:0:format=yuv420,format=yuv420p,setsar=1")


def chroma_image(image: Image.Image, chroma: Chroma, picture: Image.Image | None = None) -> Image.Image:
    """O mesmo efeito num quadro da prévia."""
    similarity, blend = _amounts(chroma)
    pixels = np.asarray(image.convert("RGB"), dtype=np.float32)
    u, v = _uv(pixels)
    key = np.asarray(_rgb(chroma.color), dtype=np.float32)[None, None]
    ku, kv = _uv(key)
    distance = np.sqrt((u - ku) ** 2 + (v - kv) ** 2) * (224 / 255) / (255 * math.sqrt(2))
    alpha = np.clip((distance - similarity) / blend, 0, 1)[..., None]
    spill = _spill(chroma.color)
    if spill:
        channel = 1 if spill == "green" else 2
        others = pixels[..., [i for i in range(3) if i != channel]].max(axis=2)
        pixels = pixels.copy()
        pixels[..., channel] = np.minimum(pixels[..., channel], others)
    if chroma.kind != "cor" and picture is not None:  # ``picture`` já vem desfocada quando é o caso
        behind = ImageOps.fit(picture, image.size, Image.Resampling.BILINEAR)
    else:
        behind = Image.new("RGB", image.size, _rgb(chroma.fill))
    made = pixels * alpha + np.asarray(behind, dtype=np.float32) * (1 - alpha)
    return Image.fromarray(made.astype(np.uint8), "RGB")


def blurred(picture: Image.Image) -> Image.Image:
    return picture.filter(ImageFilter.GaussianBlur(max(4, min(picture.size) / 45)))


def guess_color(image: Image.Image) -> str:
    """A cor mais provável do pano: a que domina as beiradas de cima e dos lados."""
    pixels = np.asarray(image.convert("RGB"), dtype=np.int32)
    high, wide = pixels.shape[:2]
    edge = np.concatenate((pixels[:max(2, high // 8)].reshape(-1, 3), pixels[:, :max(2, wide // 10)].reshape(-1, 3),
                           pixels[:, -max(2, wide // 10):].reshape(-1, 3)))
    green = edge[(edge[:, 1] > edge[:, 0] + 30) & (edge[:, 1] > edge[:, 2] + 20)]
    blue = edge[(edge[:, 2] > edge[:, 0] + 30) & (edge[:, 2] > edge[:, 1] + 20)]
    best = max((green, blue), key=len)
    if len(best) < len(edge) // 10:
        return "#00c000"
    return "#%02x%02x%02x" % tuple(int(value) for value in np.median(best, axis=0))


# ---------------------------------------------------------------- zoom nas falas
ZOOMS = {0: "Não", 4: "Pouco", 8: "Médio", 12: "Forte"}
CENTER = (.5, .45)


def zoom_filter(percent: int, size: tuple[int, int], center) -> str:
    wide, high = size
    cw, ch = int(wide / (1 + percent / 100)) // 2 * 2, int(high / (1 + percent / 100)) // 2 * 2
    left = min(max(0, round(center[0] * wide - cw / 2)), wide - cw) // 2 * 2
    top = min(max(0, round(center[1] * high - ch / 2)), high - ch) // 2 * 2
    return f"crop={cw}:{ch}:{left}:{top},scale={wide}:{high}:flags=bicubic,setsar=1"


def zoom_image(image: Image.Image, percent: int, center) -> Image.Image:
    wide, high = image.size
    cw, ch = wide / (1 + percent / 100), high / (1 + percent / 100)
    left = min(max(0.0, center[0] * wide - cw / 2), wide - cw)
    top = min(max(0.0, center[1] * high - ch / 2), high - ch)
    return image.resize(image.size, Image.Resampling.BILINEAR, box=(left, top, left + cw, top + ch))


def switch_points(phrases, pauses, total: float, least: float = 2.5) -> tuple:
    """Onde o zoom entra e sai: no começo das frases ou, sem legenda, nas pausas da fala."""
    wanted = [p.start for p in phrases] if phrases else [(a + b) / 2 for a, b in pauses or []]
    if not wanted:
        wanted = [n * 4.0 for n in range(1, int(total // 4) + 1)]
    result = []
    for point in sorted(wanted):
        if point >= least and point <= total - 1 and (not result or point - result[-1] >= least):
            result.append(round(point, 3))
    return tuple(result)


def face_center(root: Path, video: Path, seconds: float) -> tuple[float, float]:
    """Onde está o rosto, pela ferramenta local de enquadramento; sem ela, um pouco acima do meio."""
    python = Path(root) / "Ferramentas" / "plugins" / "subject" / "Scripts" / "python.exe"
    model = Path(root) / "Modelos" / "blaze_face_short_range.tflite"
    script = Path(__file__).with_name("reels_subject.py")
    if not (python.is_file() and model.is_file() and script.is_file()):
        return CENTER
    from reels_compare import _tools
    try:
        process = extra.start([python, "-B", script, _tools(Path(root)) / "ffmpeg.exe", video, model, "0",
                               f"{min(seconds, 60.0):.3f}"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            data = process.communicate(timeout=45)[0]
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        found = json.loads(data.decode("utf-8"))
        return round(float(found["x"]), 3), round(float(found["y"]), 3)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return CENTER


# ---------------------------------------------------------------- vídeo tremido
STEADY = {0: "Não", 1: "Pouco", 2: "Médio", 3: "Muito"}
_STEADY = {1: (8, 3), 2: (16, 6), 3: (30, 10)}  # quadros olhados para cada lado, e % cortado das bordas


def steady_crop(strength: int) -> int:
    return _STEADY[strength][1]


def steady_filters(strength: int, data: str) -> tuple[str, str]:
    """(análise, correção) com o vidstab."""
    smoothing, zoom = _STEADY[strength]
    return (f"vidstabdetect=shakiness=6:accuracy=10:result={data}",
            f"vidstabtransform=input={data}:smoothing={smoothing}:zoom={zoom}:optzoom=0:interpol=bicubic:crop=black")


# ---------------------------------------------------------------- mudar a voz
VOICES = {"normal": "Normal", "grossa": "Mais grossa", "fina": "Mais fina", "robo": "Robô", "eco": "Com eco"}
_VOICES = {"grossa": "rubberband=pitch=0.79:formant=preserved",
           "fina": "rubberband=pitch=1.33",
           "robo": "afftfilt=real='hypot(re,im)':imag='0':win_size=1024:overlap=0.75,volume=1.3",
           "eco": "aecho=0.8:0.75:90|180:0.4|0.2"}


def voice_filter(kind: str, seconds: float) -> str:
    """Sem mudar a duração."""
    if kind == "normal":
        return ""
    return (f"{_VOICES[kind]},aresample=48000,apad,atrim=end={seconds:.6f},"
            "alimiter=limit=0.95:level=false:latency=true")


# ---------------------------------------------------------------- sons curtos
RATE = 48000
SOUNDS = {"pop": "Pop", "whoosh": "Vento (whoosh)", "ding": "Sino (ding)", "clique": "Clique", "batida": "Batida",
          "erro": "Erro", "suspense": "Suspense"}


def _noise(n: int, seed: int) -> np.ndarray:
    return np.random.default_rng(seed).uniform(-1, 1, n)


def _make(name: str) -> np.ndarray:
    def time(seconds):
        return np.arange(int(seconds * RATE)) / RATE

    if name == "pop":
        t = time(.12)
        sound = np.sin(2 * np.pi * (380 * t + 2200 * t * t)) * np.exp(-t * 38) * np.minimum(1, t / .004)
    elif name == "whoosh":
        t = time(.7)
        noise, smooth, state = _noise(len(t), 1), np.empty(len(t)), 0.0
        # filtro que abre e fecha: o "vento" passando
        amount = .01 + .22 * np.sin(np.pi * t / .7) ** 2
        for i, value in enumerate(noise):
            state += amount[i] * (value - state)
            smooth[i] = state
        sound = smooth * np.sin(np.pi * t / .7) ** 2
    elif name == "ding":
        t = time(1.2)
        sound = sum(a * np.sin(2 * np.pi * f * t) * np.exp(-t * d) for f, a, d in
                    ((1318.5, 1.0, 3.5), (2637, .45, 5), (3955, .2, 7))) * np.minimum(1, t / .003)
    elif name == "clique":
        t = time(.05)
        sound = (_noise(len(t), 2) * .5 + np.sin(2 * np.pi * 2400 * t)) * np.exp(-t * 220)
    elif name == "batida":
        t = time(.45)
        sound = np.sin(2 * np.pi * (55 * t + 70 * (1 - np.exp(-t * 28)) / 28)) * np.exp(-t * 9)
        sound[:400] += _noise(400, 3) * np.linspace(.35, 0, 400)
    elif name == "erro":
        t = time(.5)
        sound = np.sign(np.sin(2 * np.pi * 150 * t)) * .6 + np.sin(2 * np.pi * 155 * t)
        sound *= np.where((t > .22) & (t < .28), 0, 1) * np.minimum(1, t / .01) * np.minimum(1, (.5 - t) / .05)
    else:  # suspense
        t = time(2.5)
        sound = sum(np.sin(2 * np.pi * f * t + np.sin(2 * np.pi * 5 * t) * .6) for f in (110, 116.5, 164.8, 55))
        sound *= (t / 2.5) ** 1.6 * np.minimum(1, (2.5 - t) / .08) * (.75 + .25 * np.sin(2 * np.pi * (4 + 3 * t) * t))
    return sound / max(1e-9, np.abs(sound).max()) * .7  # folga para não estourar quando somado


def sound_path(root: Path, name: str) -> Path:
    """O som pronto em Modelos/sons; criado na primeira vez."""
    if name not in SOUNDS:
        return Path(name)  # arquivo da pessoa
    folder = Path(root) / "Modelos" / "sons"
    target = folder / f"{name}.wav"
    if not target.is_file():
        folder.mkdir(parents=True, exist_ok=True)
        data = (_make(name) * 32767).astype(np.int16)
        partial = target.with_suffix(".tmp")
        with wave.open(str(partial), "wb") as out:
            out.setnchannels(2)
            out.setsampwidth(2)
            out.setframerate(RATE)
            out.writeframes(np.repeat(data, 2).tobytes())
        os.replace(partial, target)
    return target
