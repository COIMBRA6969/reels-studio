"""Depois de gravar: cortar as pontas, guardar só o som e fazer GIF. O vídeo original nunca é mudado."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess

import foco_gravar as motor
from foco_gravar import Check, FocoError, Result

GIF_LONGEST = 15.0


def facts(root: Path, path: Path) -> dict:
    """seconds, sound, fps, width e height."""
    try:
        found = json.loads(motor._call([motor._tool(root, "ffprobe"), "-v", "error", "-show_streams", "-show_format", "-of", "json", path],
                                       timeout=30))
        tracks = {stream["codec_type"]: stream for stream in found["streams"]}
        video = tracks["video"]
        up, down = video["avg_frame_rate"].split("/")
        return {"seconds": float(video.get("duration") or found["format"]["duration"]), "sound": tracks.get("audio"),
                "fps": float(up) / float(down), "width": video["width"], "height": video["height"]}
    except (FocoError, OSError, KeyError, ValueError, ZeroDivisionError, subprocess.SubprocessError):
        raise FocoError("Não consegui abrir esse vídeo. Ele pode ter sido apagado ou mudado de lugar.") from None


def free_name(folder: Path, stem: str, suffix: str) -> Path:
    """Nunca por cima de outro arquivo."""
    target, number = folder / f"{stem}{suffix}", 2
    while target.exists():
        target, number = folder / f"{stem} ({number}){suffix}", number + 1
    return target


def _work(root: Path, command: list, target: Path, seconds: float, report) -> None:
    """Roda num arquivo provisório e só dá o nome certo no fim."""
    partial = target.with_name(target.name + ".parcial")
    if shutil.disk_usage(target.parent).free < 300 << 20:
        raise FocoError("Falta espaço no computador. Apague algumas coisas e tente de novo.")
    process = None
    try:
        process = motor._start([motor._tool(root), "-v", "error", "-nostdin", "-progress", "pipe:1", *command, "-y", partial],
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        for line in process.stdout:
            key, _, value = line.decode("ascii", "replace").strip().partition("=")
            if key == "out_time_us" and value.isdigit():
                report(min(0.97, int(value) / 1e6 / max(0.1, seconds)))
        if process.wait(60) or not partial.stat().st_size:
            raise FocoError("Não consegui salvar. Veja se o computador tem espaço livre e tente de novo.")
        os.rename(partial, target)
    except OSError:
        raise FocoError("Não consegui salvar. Veja se o computador tem espaço livre e tente de novo.") from None
    finally:
        if process is not None and process.poll() is None:
            process.kill()
            process.wait(5)
        partial.unlink(missing_ok=True)


def scale(width: int, height: int, size: str) -> list[str]:
    """Muda o tamanho sem esticar; "original" não mexe."""
    box = motor.SIZES[size]
    if box is None:
        return []
    wide, high = box if width >= height else box[::-1]
    return ["-vf", f"scale={wide}:{high}:force_original_aspect_ratio=decrease:force_divisible_by=2:flags=lanczos,setsar=1"]


def video(root: Path, path: Path, report=lambda part: None, *, start: float = 0.0, end: float | None = None, quality: str = "boa",
          size: str = "original") -> Result:
    """Outro MP4 ao lado do original: inteiro, ou só o pedaço entre ``start`` e ``end``."""
    info = facts(root, path)
    start, end, part = max(0.0, start), min(info["seconds"], end or info["seconds"]), end is not None
    if end - start < 0.5:
        raise FocoError("Sobrou muito pouco vídeo. Deixe pelo menos meio segundo." if part else "Esse vídeo é curto demais.")
    seconds = end - start
    stem = re.sub(r"(-trecho)?( ?\(\d+\))?$", "", path.stem) + "-trecho" if part else re.sub(r" ?\(\d+\)$", "", path.stem)
    target = free_name(path.parent, stem, ".mp4")
    sound = ["-c:a", "aac", "-aac_coder", "fast", "-b:a", "192k", "-ac", "2"] if info["sound"] else []
    name = motor.encoder(root)
    _work(root, ["-ss", f"{start:.4f}", "-i", path, "-t", f"{seconds:.4f}", "-map", "0:v:0", "-map", "0:a:0?",
                 *scale(info["width"], info["height"], size), *motor._codec(name, 1, quality), *motor._COLOUR, "-g", round(info["fps"] * 2),
                 *sound, "-map_metadata", "-1", "-movflags", "+faststart", "-f", "mp4"], target, seconds, report)
    made = facts(root, target)
    good = abs(made["seconds"] - seconds) < 0.15 and bool(made["sound"]) == bool(info["sound"])
    if made["sound"]:
        good = good and abs(float(made["sound"].get("duration", 0)) - made["seconds"]) < 0.15
    text = ("Cortado e conferido." if part else "Salvo e conferido.") if good else "O vídeo pode não ter ficado certo. Assista para conferir."
    return Result(target, made["seconds"], [Check(good, text)])


MP3 = {"leve": "128k", "boa": "192k", "maxima": "320k"}
GIF_SIZES = {"pequeno": 360, "medio": 560, "grande": 800}
GIF = {"leve": (8, 96), "boa": (12, 160), "maxima": (20, 256)}  # imagens por segundo e cores


def only_sound(root: Path, path: Path, report=lambda part: None, *, quality: str = "boa") -> Path:
    info = facts(root, path)
    if not info["sound"]:
        raise FocoError("Esse vídeo não tem som.")
    target = free_name(path.parent, path.stem, ".mp3")
    _work(root, ["-i", path, "-vn", "-map", "0:a:0", "-c:a", "libmp3lame", "-b:a", MP3[quality], "-map_metadata", "-1", "-f", "mp3"], target,
          info["seconds"], report)
    return target


def gif(root: Path, path: Path, report=lambda part: None, *, quality: str = "boa", size: str = "medio") -> Path:
    """Os primeiros 15 segundos, pequeno o bastante para mandar em conversa."""
    info = facts(root, path)
    target = free_name(path.parent, path.stem, ".gif")
    side, (fps, colors) = GIF_SIZES[size], GIF[quality]
    seconds = min(GIF_LONGEST, info["seconds"])
    _work(root, ["-t", f"{seconds:.3f}", "-i", path, "-an", "-filter_complex",
                 f"[0:v]fps={fps},scale=w='min({side},iw)':h='min({side},ih)':force_original_aspect_ratio=decrease:flags=lanczos,split[a][b];"
                 f"[a]palettegen=max_colors={colors}:stats_mode=diff[cores];[b][cores]paletteuse=dither=bayer:bayer_scale=4:diff_mode=rectangle",
                 "-loop", "0", "-f", "gif"], target, seconds, report)
    return target
