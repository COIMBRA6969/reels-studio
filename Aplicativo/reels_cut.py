"""Corte simples feito pela pessoa e entrada das gravações da extensão Foco.

O arquivo original nunca é alterado: tudo sai como arquivo novo em ``Cortados``.
A Foco salva ``Foco-<código>-<data>.mp4|mkv|webm``; gravação de navegador pode vir
sem duração nem índice, por isso passa por ``prepare`` antes de abrir ou cortar.
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass, replace
import io
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time

import numpy as np
from PIL import Image

from editar_reels import color_conversion
from reels_compare import CompareError, _run, _tools
import reels_cut_extra as extra
import reels_cut_fx as fx
import reels_cut_art as art
import reels_cut_censor as censor
import reels_cut_inset as inset
import reels_cut_motion as motion
import reels_cut_time as timing
import reels_cut_join as join
import reels_cut_layers as layers
import reels_denoise
import reels_formats
import reels_photo_edit
import reels_names
import reels_places
import reels_prefs
import reels_stickers as stickers

RECORDING = re.compile(r"Foco-[0-9a-f]{6}-\d{4}-\d\d-\d\dT[\w-]+(?:-trecho)?(?: ?\(\d+\))?\.(?:mp4|mkv|webm)", re.I)
SHORTEST = 0.1  # seconds
MAX_PIECES = 60
OPEN_PREFIX = "corte_aberto_"
SPEEDS = (0.5, 0.75, 1.0, 1.25, 1.5, 2.0)
FADE = 0.4  # seconds
TURNS = {1: "transpose=clock", 2: "hflip,vflip", 3: "transpose=cclock"}


class CutError(CompareError):
    """Mensagem pronta para mostrar à pessoa."""


TONES = ("strength", "exposure", "brightness", "contrast", "highlights", "shadows", "saturation", "warmth", "tint", "haze", "fade")


@dataclass(frozen=True)
class Look:
    """Ajustes do vídeo cortado. O padrão não muda nada."""
    speed: float = 1.0
    ratio: str = "original"  # chave de reels_photo_edit.RATIOS ou título de reels_formats.POSTS
    fit: str = "cover"  # "cover" corta as bordas; "blur" mostra a cena inteira sobre fundo desfocado
    turns: int = 0  # quartos de volta, no sentido do relógio
    flip: bool = False
    volume: int = 100  # 0 a 200
    filter: str = "Original"
    tone: tuple = ()  # (("brightness", 20), ...): os ajustes de cor à mão; nomes em TONES
    fade: bool = False
    clean: bool = False  # reduzir ruído da voz
    texts: tuple = ()  # reels_cut_extra.Title
    music: extra.Music | None = None
    voice: extra.Voice | None = None
    more: tuple = ()  # caminhos dos vídeos juntados depois do primeiro
    join_fit: str = "blur"  # vídeo de outro tamanho: "blur" ou "cover"
    transition: str = "seca"  # chave de reels_cut_join.TRANSITIONS
    stickers: tuple = ()  # reels_stickers.Sticker; tempos do vídeo pronto
    captions: tuple = ()  # reels_cut_layers.Phrase; tempos do vídeo original
    caption_style: layers.Style = layers.Style()
    area: tuple = ()  # (x, y, largura, altura), de 0 a 1 no quadro já virado: só este canto fica
    size: float = 0.0  # enquadramento: 0 = automático; senão, quantas vezes o "caber inteiro"
    pan: tuple = (0.5, 0.5)  # para onde a cena anda dentro do formato (0 a 1)
    insets: tuple = ()  # vídeos na telinha
    moves: tuple = ()  # (a, b, (zoom, x, y) no começo, (zoom, x, y) no fim), em segundos do original
    imagefx: tuple = ()  # (a, b, efeito)
    backwards: tuple = ()  # (a, b) que tocam ao contrário
    censor: tuple = ()  # (a, b, palavra) cobertos no som; "" = momento marcado à mão
    censor_sound: str = "bip"  # ou "silencio", "abafado"
    censor_mask: bool = True  # esconder a palavra na legenda
    full: bool = False  # escolhas do "Salvar": sem o limite de tamanho da rede,
    short: int = 0  # lado menor do vídeo pronto (0 = como sai normalmente),
    crf: int = 18  # qualidade (maior = arquivo menor)
    fps: int = 0  # e quadros por segundo (0 = como o vídeo)
    heard: tuple = ()  # trechos (do original) em que a fala já foi ouvida
    speeds: tuple = ()  # (começo, fim, fator) no original, além de ``speed``
    holds: tuple = ()  # (momento no original, segundos) com a imagem parada
    zoom: int = 0  # % do "zoom nas falas"
    zoom_points: tuple = ()  # onde o zoom entra e sai, no original
    zoom_centers: tuple = ()  # (x, y) do rosto em cada vídeo
    chroma: fx.Chroma | None = None
    steady: int = 0  # 1 a 3: firmar o vídeo tremido
    voice_effect: str = "normal"
    effects: tuple = ()  # reels_cut_extra.Effect; tempos do vídeo pronto
    speeches: tuple = ()  # reels_cut_extra.Speech; tempos do vídeo pronto

    def __post_init__(self):
        if (self.speed not in SPEEDS or self.fit not in ("cover", "blur", "black", "white")
                or self.ratio not in reels_photo_edit.RATIOS and self.ratio not in reels_formats.POSTS
                or self.turns not in (0, 1, 2, 3) or not 0 <= self.volume <= 200
                or any(name not in TONES or not -100 <= value <= 100 for name, value in self.tone)
                or self.filter not in reels_photo_edit.FILTERS or len(self.texts) > extra.MAX_TEXTS
                or self.join_fit not in ("blur", "cover") or self.transition not in join.TRANSITIONS
                or len(self.more) >= join.MAX_VIDEOS or len(self.stickers) > stickers.MAX_STICKERS
                or not 0 <= self.size <= 40 or len(self.pan) != 2 or any(not 0 <= v <= 1 for v in self.pan)
                or self.area and (len(self.area) != 4 or not all(0 <= v <= 1 for v in self.area) or min(self.area[2:]) < .02)
                or self.zoom not in fx.ZOOMS or self.steady not in fx.STEADY or self.voice_effect not in fx.VOICES
                or any(factor not in timing.SPEEDS for _, _, factor in self.speeds)
                or any(not 0 < seconds <= timing.HOLD_MOST for _, seconds in self.holds)
                or any(name not in art.EFFECTS for _, _, name in self.imagefx)
                or self.censor_sound not in censor.SOUNDS or any(not 0 <= a < b for a, b, _ in self.censor)
                or any(not 0 < b - a <= art.BACKWARDS_MOST + .1 for a, b in self.backwards)):
            raise CutError("Os ajustes do vídeo não são válidos.")


@dataclass(frozen=True)
class Recording:
    path: Path
    when: float
    size: int


def downloads_folder() -> Path:
    """The real Downloads folder, also when it was moved to another drive."""
    if os.name == "nt":
        class Guid(ctypes.Structure):
            _fields_ = [("a", ctypes.c_uint32), ("b", ctypes.c_uint16), ("c", ctypes.c_uint16), ("d", ctypes.c_ubyte * 8)]

        code = Guid(0x374DE290, 0x123F, 0x4565, (ctypes.c_ubyte * 8)(0x91, 0x64, 0x39, 0xC4, 0x92, 0x5E, 0x46, 0x7B))
        answer = ctypes.c_wchar_p()
        if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(code), 0, None, ctypes.byref(answer)) == 0:
            folder = Path(answer.value)
            ctypes.windll.ole32.CoTaskMemFree(answer)
            return folder
    return Path.home() / "Downloads"


def recordings(folders=None, amount: int = 30) -> list[Recording]:
    """Newest Foco recordings; only names from that extension are listed."""
    found = {}
    for folder in folders or [downloads_folder()]:
        try:
            entries = list(os.scandir(folder))
        except OSError:
            continue
        for entry in entries:
            try:
                if RECORDING.fullmatch(entry.name) and entry.is_file():
                    info = entry.stat()
                    # Still being written while the size is zero or just changed.
                    if info.st_size and time.time() - info.st_mtime > 2:
                        found[os.path.normcase(entry.path)] = Recording(Path(entry.path), info.st_mtime, info.st_size)
            except OSError:
                continue
    return sorted(found.values(), key=lambda item: item.when, reverse=True)[:amount]


def _facts(root: Path, path: Path) -> dict:
    data = json.loads(_run([_tools(root) / "ffprobe.exe", "-v", "error", "-show_streams", "-show_format", "-of", "json",
                            path], timeout=60).stdout)
    video = next((s for s in data["streams"] if s["codec_type"] == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
    if video is None:
        raise CutError("Esse arquivo não tem imagem de vídeo.")
    audio = next((s for s in data["streams"] if s["codec_type"] == "audio"), None)
    try:
        seconds = float(video.get("duration") or data["format"].get("duration") or 0)
    except ValueError:
        seconds = 0.0
    rate = 30.0
    for key in ("avg_frame_rate", "r_frame_rate"):
        up, _, down = video.get(key, "0/0").partition("/")
        if float(down or 0) and 1 <= float(up) / float(down) <= 240:
            rate = float(up) / float(down)
            break
    return {"video": video, "audio": audio, "seconds": seconds if math.isfinite(seconds) else 0.0,
            "rate": min(60, max(24, round(rate)))}


def _save(root: Path, name: str, build) -> Path:
    """Build in a temporary folder, then copy to a free name in Cortados."""
    folder, scratch = reels_places.videos(root, "Cortados"), Path(root) / "Temp"
    folder.mkdir(exist_ok=True)
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="corte_", dir=scratch) as work:
        made = Path(work) / "corte.mp4"
        try:
            build(made)
        except RuntimeError as exc:
            if isinstance(exc, CompareError):
                raise
            raise CutError("Não consegui salvar o vídeo. Confira o espaço no disco e tente de novo.") from exc
        number = 1
        while True:
            target = folder / f"{name or reels_names.next_stem(folder, 'Vídeo')}{'' if number == 1 or not name else f' {number}'}.mp4"
            number += 1
            try:
                with made.open("rb") as origin, target.open("xb") as copy:
                    shutil.copyfileobj(origin, copy, 1 << 20)
            except FileExistsError:
                continue
            except OSError:
                target.unlink(missing_ok=True)
                raise CutError("Não consegui salvar o vídeo. Confira o espaço no disco.") from None
            return target


VIDEO_OPTIONS = ["-c:v", "libx264", "-crf", "18", "-preset", "fast", "-threads", str(min(4, extra.CORES)), "-pix_fmt", "yuv420p",
                 "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv"]
AUDIO_OPTIONS = ["-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2"]
EVEN = "crop=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1"


def _render(root: Path, args, total: int, folder: Path, progress) -> None:
    """Exporta com o progresso real, em prioridade baixa e com metade dos núcleos."""
    threads = str(min(2, extra.CORES))
    command = [_tools(root) / "ffmpeg.exe", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-filter_threads",
               threads, "-filter_complex_threads", threads, "-progress", "pipe:1", "-stats_period", "0.5", "-nostats", *args]
    with tempfile.TemporaryFile() as errors:
        process = extra.start(command, cwd=folder, stdout=subprocess.PIPE, stderr=errors)
        try:
            for line in process.stdout:
                if progress and line.startswith(b"frame="):
                    value = line[6:].strip()
                    if value.isdigit():
                        progress(min(total, int(value)), total)
            code = process.wait(timeout=600)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            process.stdout.close()
        if code:
            errors.seek(max(0, errors.seek(0, 2) - 1500))
            raise RuntimeError(errors.read().decode("utf-8", "replace"))


def needs_prepare(root: Path, path: Path) -> bool:
    return Path(path).suffix.casefold() not in {".mp4", ".mov"} or _facts(root, path)["seconds"] <= 0


def open_copy(root: Path, path: Path) -> Path:
    """Gravação sem duração nem índice vira uma cópia temporária igual, só reorganizada; leva segundos.

    Os demais arquivos voltam como estão. Apague a cópia com ``discard_copy``.
    """
    root, path = Path(root), Path(path)
    if _facts(root, path)["seconds"] > 0:
        return path
    scratch = root / "Temp"
    scratch.mkdir(exist_ok=True)
    for old in scratch.glob(OPEN_PREFIX + "*"):  # sobras de quando o computador desligou no meio
        if time.time() - old.stat().st_mtime > 86400:
            shutil.rmtree(old, ignore_errors=True)
    made = Path(tempfile.mkdtemp(prefix=OPEN_PREFIX, dir=scratch)) / f"{path.stem[:120]}.mkv"
    try:
        _run([_tools(root) / "ffmpeg.exe", "-v", "error", "-nostdin", "-y", "-i", path, "-map", "0:V:0", "-map", "0:a:0?",
              "-c", "copy", made], timeout=900)
        if _facts(root, made)["seconds"] < SHORTEST:
            raise CutError("Essa gravação está vazia ou incompleta.")
    except BaseException:
        discard_copy(root, made)
        raise
    return made


def discard_copy(root: Path, path: Path) -> None:
    """Apaga só a pasta criada por ``open_copy``; a prévia pode levar um instante para soltar o arquivo."""
    folder = Path(path).parent
    if folder.parent != Path(root) / "Temp" or not folder.name.startswith(OPEN_PREFIX):
        return
    for _ in range(50):
        shutil.rmtree(folder, ignore_errors=True)
        if not folder.exists():
            return
        time.sleep(0.1)


def prepare(root: Path, path: Path, report=lambda text: None, progress=None) -> Path:
    """Turn a browser recording into a normal MP4 the rest of the app can open."""
    path = Path(path).resolve()
    root = Path(root).resolve()
    facts = _facts(root, path)
    encoder = _tools(root) / "ffmpeg.exe"
    report("Preparando a gravação…")
    # Packet times are cheap to read and exist even without a stored duration.
    seconds = facts["seconds"]
    if seconds <= 0:
        last = _run([_tools(root) / "ffprobe.exe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                     "packet=pts_time", "-of", "csv=p=0", path], timeout=300).stdout.decode().split()
        times = [float(value.strip(",")) for value in last if re.match(r"\d", value)]
        seconds = max(times, default=0) + 1 / facts["rate"]
    if seconds < SHORTEST:
        raise CutError("Essa gravação está vazia ou incompleta.")
    # The same recording opened again uses the copy converted before.
    for folder in dict.fromkeys((reels_places.videos(root, "Cortados"), Path(root) / "Cortados")):
        ready = folder / f"{path.stem[:120]}.mp4"
        try:
            if (ready.is_file() and ready.resolve() != path.resolve() and ready.stat().st_mtime >= path.stat().st_mtime
                    and abs(_facts(root, ready)["seconds"] - seconds) < 0.3):
                return ready
        except (OSError, CompareError):
            pass

    def build(made):
        chain = f"{color_conversion(str(encoder), facts['video'], path.name)},fps={facts['rate']},{EVEN},format=yuv420p"
        audio = ["-map", "0:a:0", "-af", "aresample=async=1:first_pts=0", *AUDIO_OPTIONS] if facts["audio"] else []
        _render(root, ["-i", str(path), "-map", "0:V:0", "-vf", chain, *VIDEO_OPTIONS, *audio,
                       "-map_metadata", "-1", "-movflags", "+faststart", str(made)],
                max(1, round(seconds * facts["rate"])), made.parent, progress)

    return _save(root, path, "", build)


def clean_pieces(pieces, seconds: float) -> list[tuple[float, float]]:
    """Pieces to keep, in the given order, inside the video."""
    result = []
    for start, end in pieces:
        start, end = max(0.0, float(start)), min(seconds, seconds if end is None else float(end))
        if not (math.isfinite(start) and math.isfinite(end)):
            raise CutError("Os pontos do corte não são válidos.")
        if end - start >= SHORTEST:
            result.append((start, end))
    if not result:
        raise CutError("Não sobrou nenhum pedaço do vídeo. Deixe pelo menos um.")
    if len(result) > MAX_PIECES:
        raise CutError(f"São pedaços demais. Use no máximo {MAX_PIECES} por vez.")
    return result


def _even(value: float, top: int = 1 << 16) -> int:
    return max(2, min(top, round(value / 2) * 2))


def crop_box(width: int, height: int, ratio: float) -> tuple[int, int]:
    """Maior pedaço do quadro (já girado) nessa proporção."""
    return ((_even(height * ratio, width), height) if width / height > ratio
            else (width, _even(width / ratio, height)))


def area_box(width: int, height: int, area) -> tuple[int, int, int, int]:
    """O canto escolhido, em pontos pares do quadro já virado."""
    wide, tall = _even(area[2] * width, width), _even(area[3] * height, height)
    return min(width - wide, round(area[0] * width / 2) * 2), min(height - tall, round(area[1] * height / 2) * 2), wide, tall


def layout(width: int, height: int, look: Look) -> tuple[int, int, int, int]:
    """Como ``_shape``, já na resolução escolhida no "Salvar"."""
    shape = _shape(width, height, look)
    if not look.short or look.short == min(shape[:2]):
        return shape
    factor = look.short / min(shape[:2])
    ratio = reels_photo_edit.ratio_of(look.ratio)
    if ratio and ratio < 1 and shape[:2] == shape[2:]:  # em pé e enchendo o quadro: proporção exata (1080 × 1920)
        tall = max(2, round(look.short / ratio / 2) * 2)
        return look.short, tall, look.short, tall
    return tuple(max(2, round(value * factor / 2) * 2) for value in shape)


def _shape(width: int, height: int, look: Look) -> tuple[int, int, int, int]:
    """Largura e altura do vídeo pronto e da cena dentro dele, a partir do quadro antes de girar. Nunca amplia."""
    if look.turns % 2:
        width, height = height, width
    if look.area:
        wide, tall = area_box(width, height, look.area)[2:]
        return wide, tall, wide, tall
    ratio = reels_photo_edit.ratio_of(look.ratio)
    if ratio is None:
        return width, height, width, height
    covering = look.fit == "cover" and not look.size
    if covering:
        wide, tall = crop_box(width, height, ratio)
    else:
        wide, tall = (width, width / ratio) if width / height > ratio else (height * ratio, height)
        shrink = min(1.0, max(width, height) / max(wide, tall))  # o lado maior não passa do original
        wide, tall = _even(wide * shrink), _even(tall * shrink)
    post = reels_formats.POSTS.get(look.ratio)
    if post and not look.full and (wide > post.width or tall > post.height):  # só reduz, até o tamanho da rede
        shrink = min(post.width / wide, post.height / tall)
        exact = abs(wide * shrink - post.width) <= 2 and abs(tall * shrink - post.height) <= 2
        wide, tall = (post.width, post.height) if exact else (_even(wide * shrink), _even(tall * shrink))
    if covering:
        return wide, tall, wide, tall
    fit = min(1.0, wide / width, tall / height)
    return wide, tall, _even(width * fit, wide), _even(height * fit, tall)


def _size(video: dict) -> tuple[int, int]:
    """Tamanho do quadro como o FFmpeg entrega: já em pé e com lados pares."""
    rotation = float(video.get("tags", {}).get("rotate", 0))
    for item in video.get("side_data_list", []):
        rotation = float(item.get("rotation", rotation))
    width, height = int(video["width"]), int(video["height"])
    if round(rotation) % 180:
        width, height = height, width
    return width // 2 * 2, height // 2 * 2


def framed(look: Look) -> bool:
    """A pessoa mexeu no enquadramento: área escolhida, tamanho, posição ou fundo liso."""
    return bool(look.area) or look.ratio != "original" and (bool(look.size) or tuple(look.pan) != (0.5, 0.5)
                                         or look.fit in ("black", "white"))


def placement(source: tuple[int, int], first: tuple[int, int], look: Look):
    """Onde a cena de um vídeo fica no formato escolhido. A prévia usa a mesma conta.

    ``source``: quadro do vídeo; ``first``: do primeiro, que define o tamanho. Devolve
    (quadro, recorte no vídeo já virado (x, y, l, a), tamanho desse recorte no quadro, canto dele no quadro).
    """
    wide, tall = layout(*first, look)[:2]
    width, height = source[::-1] if look.turns % 2 else source
    if look.area:
        x, y, across, down = area_box(width, height, look.area)
        if source != first:  # vídeo juntado de outro formato: o meio da área, sem esticar
            cw, ch = crop_box(across, down, wide / tall)
            x, y, across, down = x + (across - cw) // 4 * 2, y + (down - ch) // 4 * 2, cw, ch
        return (wide, tall), (x, y, across, down), (wide, tall), (0, 0)
    covering = look.fit == "cover" and not look.size
    scale = max(wide / width, tall / height) if covering else min(wide / width, tall / height) * (look.size or 1.0)
    across, down = max(2, round(width * scale / 2) * 2), max(2, round(height * scale / 2) * 2)
    if covering:
        across, down = max(across, wide), max(down, tall)
    x, y = round((wide - across) * look.pan[0] / 2) * 2, round((tall - down) * look.pan[1] / 2) * 2
    left, top = max(0, x), max(0, y)
    seen = max(2, min(wide, x + across) - left), max(2, min(tall, y + down) - top)
    cut = [min(length, max(2, round(shown * length / full / 2) * 2))
           for shown, full, length in zip(seen, (across, down), (width, height))]
    at = [min(length - part, max(0, round((start - corner) * length / full / 2) * 2))
          for start, corner, full, length, part in zip((left, top), (x, y), (across, down), (width, height), cut)]
    return (wide, tall), (*at, *cut), seen, (left, top)


def _framing(source: tuple[int, int], first: tuple[int, int], look: Look) -> list[str]:
    (wide, tall), (x, y, cw, ch), (vw, vh), (left, top) = placement(source, first, look)
    scene = f"crop={cw}:{ch}:{x}:{y}:exact=1,scale={vw}:{vh},setsar=1"
    if (vw, vh) == (wide, tall):
        return [scene]
    if look.fit in ("black", "white"):
        return [f"{scene},pad={wide}:{tall}:{left}:{top}:{look.fit},setsar=1"]
    small = f"{max(16, wide // 16 * 2)}:{max(16, tall // 16 * 2)}"
    return [f"split[back][front];[back]scale={small}:force_original_aspect_ratio=increase,crop={small},"
            f"gblur=sigma=3,scale={wide}:{tall}:flags=bilinear,setsar=1[blurred];[front]{scene}[scene];"
            f"[blurred][scene]overlay={left}:{top},format=yuv420p"]


def colored(look: Look) -> bool:
    return look.filter != "Original" or any(name != "strength" and value for name, value in look.tone)


def tinted(image, look: Look):
    """A cor do vídeo salvo, num quadro da prévia: a mesma tabela."""
    if not colored(look):
        return image
    tone = dict(look.tone)
    return image.filter(reels_photo_edit._table(look.filter, tone.pop("strength", 100), **tone))


def _look_filters(root: Path, size: tuple[int, int], look: Look, folder: Path) -> list[str]:
    """Giro, formato e filtro de cor. O filtro fica em ``folder``, que precisa ser a pasta atual do FFmpeg."""
    parts = []
    if look.turns:
        parts.append(TURNS[look.turns])
    if look.flip:
        parts.append("hflip")
    if look.short and look.ratio == "original" and not look.area:
        wide, tall = layout(*size, look)[:2]
        parts.append(f"scale={wide}:{tall}:flags=lanczos,setsar=1")
    if framed(look):
        parts += _framing(size, size, look)
    elif look.ratio != "original":
        wide, tall, inner_wide, inner_tall = layout(*size, look)
        if look.fit == "cover":
            box = crop_box(*(size[::-1] if look.turns % 2 else size), reels_photo_edit.ratio_of(look.ratio))
            parts.append(f"crop={box[0]}:{box[1]}")
            if box != (wide, tall):
                parts.append(f"scale={wide}:{tall},setsar=1")
        else:
            small = f"{max(16, wide // 16 * 2)}:{max(16, tall // 16 * 2)}"
            parts.append(f"split[back][front];[back]scale={small}:force_original_aspect_ratio=increase,crop={small},"
                         f"gblur=sigma=3,scale={wide}:{tall}:flags=bilinear,setsar=1[blurred];"
                         f"[front]scale={inner_wide}:{inner_tall},setsar=1[scene];"
                         f"[blurred][scene]overlay={(wide - inner_wide) // 4 * 2}:{(tall - inner_tall) // 4 * 2},"
                         "format=yuv420p")
    if colored(look):
        tone = dict(look.tone)
        reels_photo_edit.write_cube(look.filter, tone.pop("strength", 100), Path(folder) / "filtro.cube", **tone)
        parts.append("scale=in_color_matrix=bt709:in_range=tv:out_range=pc:flags=accurate_rnd+full_chroma_int,"
                     "format=gbrp,lut3d=file=filtro.cube,"
                     "scale=out_color_matrix=bt709:out_range=tv:flags=accurate_rnd+full_chroma_int,format=yuv420p,"
                     "setparams=range=limited:color_primaries=bt709:color_trc=bt709:colorspace=bt709")
    return parts


def sources_of(root: Path, path: Path, more=()) -> list:
    """O vídeo e os juntados a ele, um depois do outro na linha do tempo."""
    paths = [Path(path).resolve(), *(Path(item).resolve() for item in more)]
    for item in paths:
        if not item.is_file():
            raise CutError("O vídeo não está mais no lugar. Escolha o arquivo de novo." if len(paths) == 1
                           else f"O vídeo {item.name} não está mais no lugar. Tire-o da lista ou escolha de novo.")
    found = join.timeline(paths, lambda item: _facts(root, item), _size)
    if any(source.seconds <= 0 for source in found):
        raise CutError("Esse vídeo precisa ser preparado antes de cortar.")
    return found


def _whole_length(sources) -> float:
    return sources[-1].offset + sources[-1].seconds


def _geometry(root: Path, sources, index: int, look: Look, folder: Path) -> list[str]:
    """Giro e formato de um vídeo juntado, direto para o quadro do vídeo pronto."""
    first = sources[0].size
    if sources[index].size == first:
        parts = _look_filters(root, first, replace(look, filter="Original", tone=()), folder)
        return [part.replace("[back]", f"[back{index}]").replace("[front]", f"[front{index}]")
                    .replace("[blurred]", f"[blurred{index}]").replace("[scene]", f"[scene{index}]")
                for part in parts]
    if framed(look):
        parts = [TURNS[look.turns]] if look.turns else []
        parts += ["hflip"] if look.flip else []
        parts += _framing(sources[index].size, first, look)
        return [part.replace("[back]", f"[back{index}]").replace("[front]", f"[front{index}]")
                    .replace("[blurred]", f"[blurred{index}]").replace("[scene]", f"[scene{index}]") for part in parts]
    return join.fit_filters(sources[index].size, layout(*first, look)[:2], look.turns, look.flip, look.join_fit,
                            str(index), TURNS)


def _effects(root: Path, sources, index: int, look: Look, folder: Path, zoom: bool, tag: str) -> list[str]:
    """Zoom e fundo verde, no quadro do próprio vídeo (antes do giro e do formato)."""
    size, parts = sources[index].size, []
    if zoom and look.zoom:
        center = look.zoom_centers[index] if index < len(look.zoom_centers) else fx.CENTER
        parts.append(fx.zoom_filter(look.zoom, size, center))
    if look.chroma:
        parts.append(fx.chroma_filter(look.chroma, size, tag, folder))
    return parts


def _source_chain(root: Path, sources, index: int, look: Look, folder: Path, zoom: bool = False) -> str:
    """Do arquivo original ao quadro como entra no vídeo pronto, sem a velocidade."""
    source = sources[index]
    colour = color_conversion(str(_tools(root) / "ffmpeg.exe"), source.facts["video"], source.path.name)
    steps = [colour, EVEN, "format=yuv420p", *_effects(root, sources, index, look, folder, zoom, f"s{index}")]
    if len(sources) > 1:
        steps += _geometry(root, sources, index, look, folder)
    return ",".join(steps)


def save_sizes(first: tuple[int, int], look: Look) -> dict:
    """Resoluções que valem para este vídeo: {chave: (nome, (largura, altura), mudança no look)}.

    A primeira é a de sempre. Nunca oferece mais do que o vídeo tem.
    """
    now = layout(*first, look)[:2]
    whole = _shape(*first, replace(look, full=True, short=0))[:2]
    found = {"padrao": ("Como o original" if look.ratio == "original" else "Certo para postar", now, {})}
    if min(whole) > min(now) * 1.02:
        found["cheio"] = ("Maior", whole, {"full": True})
    for edge, name in ((2160, "4K"), (1080, "1080p"), (720, "720p")):
        if edge <= min(whole) and edge != min(now) and not (edge == min(whole) and "cheio" in found):
            change = {"full": True, "short": edge}
            found[str(edge)] = (name, layout(*first, replace(look, **change))[:2], change)
    return found


def follow_where(sources, pieces, look: Look):
    """Para o "Seguir": ``where(t, follow)`` diz em que ponto do vídeo pronto o alvo está no segundo ``t``."""
    rate = sources[0].facts["rate"]
    segs = plan_of(sources, pieces, look)

    def where(t: float, follow):
        if not segs:
            return None
        moment = timing.moment_of(segs, t, rate)
        moment = next((a + b - moment for a, b in look.backwards if a <= moment < b), moment)
        index, local = join.locate(sources, moment)
        x, y, lost = motion._at(follow[2], moment)
        source, first = sources[index].size, sources[0].size
        zoomed = any(seg.zoom and seg.source == index and seg.start - 1e-6 <= local < seg.end for seg in segs)
        center = look.zoom_centers[index] if index < len(look.zoom_centers) else fx.CENTER
        spot = None
        if framed(look) or len(sources) > 1 and look.ratio != "original" and source != first:
            spot = placement(source, first, look)
        x, y = motion.output_point(x, y, source, look, spot, layout, first, zoomed, center)
        return x, y, lost

    return where


def _quiet(root: Path, args, folder: Path) -> None:
    """Um passo auxiliar do FFmpeg."""
    process = extra.start([_tools(root) / "ffmpeg.exe", "-v", "error", "-nostdin", *args], cwd=folder,
                          stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        errors = process.communicate(timeout=900)[1]
    except subprocess.TimeoutExpired:
        process.kill()
        raise CutError("Demorou demais para inverter o pedaço.") from None
    if process.returncode:
        raise RuntimeError(errors.decode("utf-8", "replace")[-800:])


def paced(sources: list, look: Look) -> list:
    """Com outra taxa de quadros escolhida, toda a conta de tempo passa a usar a dela."""
    if not look.fps:
        return sources
    return [replace(source, facts={**source.facts, "rate": look.fps}) for source in sources]


def plan_of(sources, pieces, look: Look) -> list:
    """Os trechos do vídeo pronto (``reels_cut_time.Seg``)."""
    return timing.plan(pieces, sources, look, sources[0].facts["rate"], SHORTEST)


def events_of(sources, pieces, look: Look) -> list:
    """A legenda levada para o vídeo pronto feito destes pedaços."""
    if not look.captions:
        return []
    sources = paced(sources, look)
    rate = sources[0].facts["rate"]
    segs = plan_of(sources, pieces, look)
    real = [(sources[i].offset + a, sources[i].offset + b) for i, a, b in join.segments(pieces, sources, SHORTEST)]
    said = [p for p in look.captions  # fala ao contrário não tem legenda
            if not any(a <= (p.start + p.end) / 2 < b for a, b in look.backwards)]
    if look.censor and look.censor_mask:
        said = censor.masked(said, look.censor)
    return layers.events(said, real, lambda moment: timing.frame_of(segs, moment, rate))


def steady_copies(root: Path, sources, look: Look, pieces, folder: Path, report=lambda text: None) -> list:
    """(arquivo firmado, segundo do original em que ele começa) de cada vídeo, só do trecho usado."""
    encoder = _tools(root) / "ffmpeg.exe"
    used = join.segments(pieces, sources, SHORTEST)
    result = []
    light = reels_prefs.light(root)
    for index, source in enumerate(sources):
        mine = [(a, b) for i, a, b in used if i == index]
        if not mine:
            result.append((source.path, 0.0))
            continue
        first = max(0.0, min(a for a, _ in mine) - 0.5)
        length = max(b for _, b in mine) - first + 1.5
        report("Firmando o vídeo tremido… Isso demora um pouco.")
        detect, apply = fx.steady_filters(look.steady, f"tremor{index}.trf")
        colour = color_conversion(str(encoder), source.facts["video"], source.path.name)
        window = ["-ss", f"{first:.6f}", "-t", f"{length:.6f}", "-i", source.path, "-map", "0:V:0"]
        _pipe(root, [*window, "-vf", f"{colour},{EVEN},format=yuv420p,{detect}", "-f", "null", "-"], folder, 3600)
        made = folder / f"firme{index}.mkv"
        _pipe(root, [*window, "-map", "0:a:0?", "-vf", f"{colour},{EVEN},format=yuv420p,{apply},format=yuv420p",
                     "-c:v", "libx264", "-preset", "ultrafast" if light else "veryfast", "-crf", "15", "-c:a",
                     "pcm_s16le", "-af", "aresample=async=1:first_pts=0", "-color_range", "tv", "-colorspace", "bt709",
                     "-color_primaries", "bt709", "-color_trc", "bt709", "-threads", str(min(4, extra.CORES)), "-y",
                     made], folder, 3600)
        result.append((made, first))
    return result


def cut(root: Path, path: Path, pieces, report=lambda text: None, progress=None, look: Look = Look(),
        name: str = "", cleaned=None, offset: float = 0.0,
        whole: float | None = None, events=None) -> Path:
    """``offset`` e ``whole``: onde este arquivo começa no vídeo inteiro, para texto e música seguirem nas partes.

    ``events``: a legenda já levada para o vídeo inteiro; sem isso, é calculada dos ``pieces``.
    """
    root, path = Path(root).resolve(), Path(path).resolve()
    sources = paced(sources_of(root, path, look.more), look)
    multi, rate, speed = len(sources) > 1, sources[0].facts["rate"], look.speed
    pieces = clean_pieces(pieces, _whole_length(sources))
    parts = plan_of(sources, pieces, look)
    if not parts:
        raise CutError("Não sobrou nenhum pedaço do vídeo. Deixe pelo menos um.")
    sounding = [bool(source.facts["audio"]) for source in sources]
    original_sound = any(sounding)
    encoder = _tools(root) / "ffmpeg.exe"
    colours = [color_conversion(str(encoder), source.facts["video"], source.path.name) for source in sources]
    if any(not Path(item.path).is_file() for item in look.insets):
        raise CutError("Um vídeo da telinha não está mais no lugar. Tire-o e escolha de novo.")
    if any(not Path(item.path).is_file() for item in (*look.effects, *look.speeches)):
        raise CutError("Um som que você colocou não está mais no lugar. Tire-o e coloque de novo.")
    if look.chroma and look.chroma.kind != "cor" and not stickers.picture_ok(look.chroma.picture):
        raise CutError("A foto de fundo não está mais no lugar. Escolha de novo.")
    if stickers.missing(look.stickers):
        raise CutError("Uma imagem que você colou não está mais no lugar. Apague a figurinha e coloque de novo.")

    def build(made):
        folder = made.parent
        sounds = [source.path for source in sources]
        separate = look.clean and original_sound
        if separate:
            if cleaned is None:
                report("Reduzindo o ruído da voz…")
            sounds = cleaned or _clean_all(root, sources, folder)
        counts, cuts = [seg.frames for seg in parts], [seg.cut for seg in parts]
        videos, shifts = [source.path for source in sources], [0.0] * len(sources)
        if look.steady:
            made_steady = steady_copies(root, sources, look, pieces, folder, report)
            videos, shifts = [item for item, _ in made_steady], [first for _, first in made_steady]
            if len(videos) == 1:
                colours[0] = "null"
            else:
                for index, video in enumerate(videos):
                    if video != sources[index].path:
                        colours[index] = "null"
        total = sum(counts)
        seconds = total / rate
        size = sources[0].size
        out = layout(*size, look)[:2]
        turned = {}  # número do pedaço -> cópia ao contrário
        for index, seg in enumerate(parts):
            if seg.back:
                report("Invertendo o pedaço…")
                used = counts[index] / rate * seg.speed
                turned[index] = art.reversed_copy(
                    encoder, videos[seg.source], seg.start - shifts[seg.source], used, colours[seg.source],
                    sounding[seg.source], folder, str(index), rate, lambda args: _quiet(root, args, folder))
        loud = []
        if look.censor and original_sound:
            report("Cobrindo as palavras…")
            loud = censor.levels(encoder, sounds, sources, look.censor)
        inputs, chains, labels = [], [], ""
        for index, seg in enumerate(parts):
            source, start = seg.source, seg.start - shifts[seg.source]
            frames = counts[index]
            length = frames / rate
            used = 0.0 if seg.hold else length * seg.speed  # trecho do original
            if index in turned:
                inputs += ["-i", str(turned[index])]
            else:
                inputs += ["-ss", f"{start:.6f}", "-t", f"{used + 0.5:.6f}", "-i", str(videos[source])]
            faster = "" if seg.speed == 1 else f"setpts=PTS/{seg.speed},"
            frozen = "trim=end_frame=1," if seg.hold else ""
            shape = "".join(f",{step}" for step in _effects(root, sources, source, look, folder, seg.zoom, str(index)))
            if multi:
                shape += "".join(f",{step}" for step in _geometry(root, sources, source, look, folder))
            shape += join.dip_chain(look.transition, counts, rate, index, cuts)
            stretch = max(1.0, round(length) + 1) if seg.hold else 1
            chains.append(f"[{index}:V:0]{'null' if index in turned else colours[source]},{faster}fps={rate}:start_time=0,{frozen}"
                          f"tpad=stop_mode=clone:stop_duration={stretch:g},trim=end_frame={frames},{EVEN},"
                          f"format=yuv420p{shape},setpts=N/({rate}*TB)[v{index}]")
            labels += f"[v{index}]"
            if original_sound:
                # atempo muda a velocidade sem mudar o tom.
                tempo = timing.tempo(seg.speed)
                tempo = f"{tempo},apad,atrim=end={length:.6f}," if tempo else ""
                # Ten milliseconds of fade avoid a click at each joint.
                into, away = join.sound_fades(look.transition, counts, rate, index, cuts)
                if sounding[source] and not seg.hold:
                    number = len(parts) + index if separate and index not in turned else index
                    origin = f"[{number}:a:0]aresample=48000:async=1:first_pts=0,aformat=channel_layouts=stereo,apad,atrim=end={used:.6f},"
                    if loud:
                        origin += censor.segment_filter(look.censor, look.censor_sound, seg.at, used, loud[source],
                                                        f"cs{index}", index in turned)
                    origin += tempo
                else:
                    origin = f"anullsrc=r=48000:cl=stereo,atrim=end={length:.6f},"
                chains.append(f"{origin}afade=t=in:d={into:.6g},"
                              f"afade=t=out:st={max(0, length - away):.6f}:d={away:.6g},asetpts=N/SR/TB[a{index}]")
                labels += f"[a{index}]"
        number = len(parts)
        if separate:
            for index, seg in enumerate(parts):
                offset_of = seg.start - (shifts[seg.source] if sounds[seg.source] == videos[seg.source] else 0.0)
                inputs += ["-ss", f"{offset_of:.6f}", "-t", f"{seg.end - seg.start + 0.5 * seg.speed + 0.5:.6f}",
                           "-i", str(sounds[seg.source])]
            number *= 2
        # Suave, Deslizar e Zoom: o último quadro do pedaço anterior fica parado enquanto o novo entra.
        if look.transition in join.XFADE:
            for index in range(1, len(parts)):
                frames = join.overlap(look.transition, counts, rate, index, cuts)
                if not frames:
                    continue
                before = parts[index - 1]
                source = before.source
                still = folder / f"parado{index}.png"
                chain = _source_chain(root, sources, source, look, folder, before.zoom)
                if look.steady and videos[source] != sources[source].path:
                    chain = ",".join(["null", *chain.split(",", 1)[1:]])
                at = before.start if before.hold or before.back else before.start + (counts[index - 1] - 1) * before.speed / rate
                _last_frame(root, videos[source], chain, at - shifts[source], still, folder)
                inputs += ["-loop", "1", "-framerate", str(rate), "-t", f"{frames / rate:.6f}", "-i", str(still)]
                chains.append(f"[{number}:v:0]scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,setsar=1,"
                              f"settb=1/{rate},setpts=N[still{index}]")
                chains.append(f"[v{index}]settb=1/{rate},setpts=N,fps={rate}[fresh{index}]")
                chains.append(f"[still{index}][fresh{index}]xfade=transition={join.XFADE[look.transition]}:"
                              f"duration={frames / rate:.6f}:offset=0,format=yuv420p,trim=end_frame={counts[index]},"
                              f"setpts=N/({rate}*TB)[mixed{index}]")
                labels = labels.replace(f"[v{index}]", f"[mixed{index}]")
                number += 1

        picture = _look_filters(root, size, replace(look, ratio="original", area=(), turns=0, flip=False, short=0) if multi else look,
                                folder)
        noise = []
        if look.volume != 100:
            noise.append(f"volume={look.volume / 100:.2f}")
            if look.volume > 100:
                noise.append("alimiter=limit=0.97:level=false:latency=true")  # aumenta sem estourar
        soft = min(FADE, seconds / 2)
        shown = [item for item in look.texts
                 if item.content.strip() and item.start < offset + seconds and item.end > offset]
        pasted = [item for item in look.stickers if item.start < offset + seconds and item.end > offset]
        spoken = None
        if look.captions:
            found = events if events is not None else events_of(sources, pieces, look)
            if found:
                report("Desenhando a legenda…")
                spoken = layers.track(folder, found, look.caption_style, out, rate, round(offset * rate), total)
        added = bool(look.music or look.voice or look.effects or look.speeches)
        voiced = fx.voice_filter(look.voice_effect, seconds) if original_sound else ""
        sound_out = original_sound or added
        small = [item for item in look.insets if item.start < offset + seconds and item.end > offset]
        walking = [item for item in (*pasted, *shown) if motion.moving(item)]
        pasted = [item for item in pasted if not motion.moving(item)]
        shown = [item for item in shown if not motion.moving(item)]
        drawn_art = art.filters(look, parts, rate, round((whole or seconds) * rate), out, round(offset * rate)) \
            if look.moves or look.imagefx else []
        layered = bool(picture or shown or pasted or spoken or look.fade or small or walking or drawn_art)
        video_end = "[joined]" if layered else "[v]"
        sound_out = sound_out or any(item.sound and item.audio for item in small)
        audio_end = "[heard]" if noise or added or look.fade or voiced or any(i.sound and i.audio for i in small) else "[a]"
        chains.append(f"{labels}concat=n={len(parts)}:v=1:a={1 if original_sound else 0}{video_end}"
                      + (audio_end if original_sound else ""))
        if video_end == "[joined]":
            now = "[joined]"
            if picture:
                chains.append(f"{now}{','.join(picture)}[framed]")
                now = "[framed]"
            if drawn_art:
                chains.append(f"{now}{','.join(drawn_art)},format=yuv420p[art]")
                now = "[art]"
            small_sounds = []
            if small:
                def colour(path):
                    facts = _facts(root, Path(path))
                    return color_conversion(str(encoder), facts["video"], Path(path).name)

                more, placing, now, number, small_sounds = inset.graph(small, out, number, now, rate, offset, seconds,
                                                                       colour)
                inputs += more
                chains += placing
            where = follow_where(sources, pieces, look) if any(getattr(item, "follow", ()) for item in walking) else None
            for index, item in enumerate(walking):  # os "Esconder" que se movem vêm antes de tudo que é colado
                if getattr(item, "kind", "") == "esconder":
                    hiding, now = motion.hide_graph(item, out, folder, now, rate, offset, seconds, where, str(index))
                    chains += hiding
            if pasted:
                more, sticking, now, number = layers.sticker_graph(pasted, out, folder, now, number, rate, offset,
                                                                   seconds)
                inputs += more
                chains += sticking
            for index, item in enumerate(shown):
                image = folder / f"texto{index}.png"
                extra.layer(item, out).save(image, compress_level=1)
                inputs += ["-i", str(image)]
                begin, end = max(0.0, item.start - offset), item.end - offset
                chains.append(f"[{number}:v:0]scale=out_color_matrix=bt709:out_range=tv,format=yuva420p[words{index}]")
                chains.append(f"{now}[words{index}]overlay=0:0:enable='gte(t,{begin:.3f})*lt(t,{end:.3f})',"
                              f"format=yuv420p[over{index}]")
                now, number = f"[over{index}]", number + 1
            for index, item in enumerate(walking):
                if getattr(item, "kind", "") == "esconder":
                    continue
                name = motion.track(folder, item, out, rate, offset, seconds, where, str(index))
                if not name:
                    continue
                inputs += ["-f", "concat", "-safe", "0", "-i", name]
                chains.append(f"[{number}:v:0]fps={rate},scale=out_color_matrix=bt709:out_range=tv,format=yuva420p[walk{index}]")
                chains.append(f"{now}[walk{index}]overlay=0:0:eof_action=pass,format=yuv420p[walked{index}]")
                now, number = f"[walked{index}]", number + 1
            if spoken:
                name, left, top = spoken
                inputs += ["-f", "concat", "-safe", "0", "-i", name]
                chains.append(f"[{number}:v:0]scale=out_color_matrix=bt709:out_range=tv,format=yuva420p[spoken]")
                chains.append(f"{now}[spoken]overlay={left}:{top}:eof_action=pass,format=yuv420p[captioned]")
                now, number = "[captioned]", number + 1
            fading = f"fade=t=in:d={soft:.3f},fade=t=out:st={seconds - soft:.6f}:d={soft:.3f}" if look.fade else "null"
            chains.append(f"{now}{fading}[v]")
        if sound_out and audio_end == "[heard]":
            now = "[heard]"
            if not original_sound:
                chains.append(f"anullsrc=r=48000:cl=stereo,atrim=end={seconds:.6f}[heard]")
            if voiced:
                chains.append(f"{now}{voiced}[voiced]")
                now = "[voiced]"
            if noise:
                chains.append(f"{now}{','.join(noise)}[levelled]")
                now = "[levelled]"
            if added:
                more, mixing, now = extra.mix(now, look, offset, whole or seconds, seconds, number)
                inputs += more
                chains += mixing
            if layered and small_sounds:
                chains.append(f"{now}{''.join(small_sounds)}amix=inputs={len(small_sounds) + 1}:duration=first:normalize=0,"
                              "alimiter=limit=0.97:level=false:latency=true[withsmall]")
                now = "[withsmall]"
            fading = (f"afade=t=in:d={soft:.3f},afade=t=out:st={seconds - soft:.6f}:d={soft:.3f}"
                      if look.fade else "anull")
            chains.append(f"{now}{fading}[a]")
        report("Cortando o vídeo…")
        audio = ["-map", "[a]", *AUDIO_OPTIONS] if sound_out else []
        graph = ";".join(chains)
        script = ["-filter_complex", graph]
        if len(graph) > 12000:  # linha de comando do Windows tem limite
            (folder / "filtros.txt").write_text(graph, encoding="utf-8")
            script = ["-/filter_complex", "filtros.txt"]
        options = list(VIDEO_OPTIONS)
        options[options.index("-crf") + 1] = str(look.crf)
        _render(root, [*inputs, *script, "-map", "[v]", *options,
                       "-r", str(rate), *audio, "-t", f"{seconds:.6f}", "-map_metadata", "-1",
                       "-movflags", "+faststart", str(made)], total, folder, progress)
        if abs(_facts(root, made)["seconds"] - seconds) > 0.15:
            raise CutError("O corte saiu com a duração errada e foi descartado. O original está intacto.")

    return _save(root, name, build)


def _last_frame(root: Path, path: Path, chain: str, moment: float, target: Path, folder: Path) -> None:
    chain += ",scale=in_color_matrix=bt709:in_range=tv:out_range=pc:flags=accurate_rnd+full_chroma_int,format=rgb24"
    for at in (moment, moment - 0.2, moment - 1.0):  # no fim do arquivo a imagem pode acabar antes do som
        data = _pipe(root, ["-ss", f"{max(0.0, at):.6f}", "-i", path, "-map", "0:V:0", "-vf", chain, "-frames:v", "1",
                            "-f", "image2pipe", "-c:v", "png", "-"], folder)
        if data:
            target.write_bytes(data)
            return
    raise CutError("Não consegui preparar a passagem. Escolha a passagem Seca.")


def _clean_all(root: Path, sources, folder: Path) -> list:
    """O som de cada vídeo sem ruído, uma vez só."""
    result = []
    for index, source in enumerate(sources):
        result.append(_clean_voice(root, source.path, folder, f"voz{index or ''}.wav") if source.facts["audio"]
                      else source.path)
    return result


def _clean_voice(root: Path, path: Path, folder: Path, name: str = "voz.wav") -> Path:
    try:
        return reels_denoise.clean_audio(root, path, folder / name, str(_tools(root) / "ffmpeg.exe"),
                                         str(_tools(root) / "ffprobe.exe"))
    except FileNotFoundError:
        raise CutError("A redução de ruído não está instalada. Desmarque essa opção.") from None
    except (ValueError, RuntimeError) as exc:
        raise CutError("Não consegui reduzir o ruído deste vídeo. Desmarque essa opção.") from exc


# ---------------------------------------------------------------- partes
def split_parts(root: Path, path: Path, pieces, limit: float, speed: float = 1.0,
                more=(), look: Look | None = None) -> list[list[tuple[float, float]]]:
    """Divide o que vai ficar em partes de até ``limit`` segundos prontos, de preferência numa pausa da fala."""
    root, path = Path(root), Path(path)
    look = look or Look(speed=speed, more=tuple(more))
    sources = paced(sources_of(root, path, look.more), look)
    rate = sources[0].facts["rate"]
    segs = plan_of(sources, clean_pieces(pieces, _whole_length(sources)), replace(look, zoom=0))
    heard = _listen(root, path, look.more) if any(source.facts["audio"] for source in sources) else None
    capacity = int(limit * rate)
    result, current, free = [], [], capacity

    def add(a, b):
        if current and abs(current[-1][1] - a) < 1e-6:
            current[-1] = (current[-1][0], b)
        elif b - a >= SHORTEST - 1e-6:
            current.append((a, b))

    def close():
        nonlocal current, free
        if current:
            result.append(current)
        current, free = [], capacity

    for seg in segs:
        start, end = seg.at, seg.at + (seg.end - seg.start)
        if seg.back:  # um pedaço ao contrário não é partido: as metades sairiam na ordem errada
            if seg.frames > free:
                close()
            add(start, end)
            free -= seg.frames
            continue
        if seg.hold:  # a imagem parada fica junto do ponto dela
            if seg.frames > free:
                close()
                add(start, start + SHORTEST)
            free -= seg.frames
            continue
        while end - start >= 1.5 / rate:
            frames = max(1, round((end - start) / seg.speed * rate))
            if frames <= free:
                add(start, end)
                free -= frames
                break
            at = start + free * seg.speed / rate
            if at - start >= 1.0 or not current:
                if heard and _talking(heard, at):  # volta até 3 segundos atrás de um silêncio
                    lowest = max(start + 1.0, at - 3.0)
                    at = next((n / 100 for n in range(int(at * 100), int(lowest * 100), -1) if _silent(heard, n)), at)
                add(start, at)
                start = at
            close()
    close()
    return result


def cut_parts(root: Path, path: Path, pieces, limit: float, report=lambda text: None, progress=None,
              look: Look = Look()) -> list[tuple[Path, list]]:
    """Salva ``… parte 1.mp4``, ``… parte 2``… sem sobrescrever; devolve (arquivo, pedaços) de cada parte."""
    root, path = Path(root).resolve(), Path(path).resolve()
    report("Dividindo em partes…")
    parts = split_parts(root, path, pieces, limit, look=look)
    sources = sources_of(root, path, look.more)
    scratch = root / "Temp"
    scratch.mkdir(exist_ok=True)
    made, stem = [], reels_names.next_stem(reels_places.videos(root, "Cortados"), "Vídeo")
    with tempfile.TemporaryDirectory(prefix="corte_", dir=scratch) as work:
        cleaned = None
        if look.clean and any(source.facts["audio"] for source in sources):
            report("Reduzindo o ruído da voz…")
            cleaned = _clean_all(root, sources, Path(work))  # uma vez só para todas as partes
        lengths, events = parts_timing(sources, parts, look)
        for index, part in enumerate(parts):
            report(f"Salvando a parte {index + 1} de {len(parts)}…")

            def step(done, total, index=index):
                if progress:
                    progress(index + done / max(1, total), len(parts))

            made.append((cut(root, path, part, progress=step, look=look, name=f"{stem} parte {index + 1}",
                             cleaned=cleaned, offset=sum(lengths[:index]), whole=sum(lengths), events=events), part))
    return made


def parts_timing(sources, parts, look: Look):
    """Duração de cada parte e a legenda do vídeo inteiro (quadros contados de uma parte para a outra)."""
    sources = paced(sources, look)
    rate = sources[0].facts["rate"]
    lengths, events, before = [], [], 0
    for part in parts:
        pieces = clean_pieces(part, _whole_length(sources))
        frames = timing.total(plan_of(sources, pieces, look))
        events += [(a + before, b + before, text) for a, b, text in events_of(sources, pieces, look)]
        lengths.append(frames / rate)
        before += frames
    return lengths, events


def final_frames(sources, pieces, look: Look) -> int:
    """Quantos quadros o vídeo pronto desses pedaços vai ter."""
    return timing.total(plan_of(paced(sources, look), pieces, look))


# ---------------------------------------------------------------- foto do momento
def _pipe(root: Path, args, folder: Path | None = None, limit: float = 300) -> bytes:
    process = None
    try:
        process = extra.start([_tools(root) / "ffmpeg.exe", "-v", "error", "-nostdin", *args], cwd=folder,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        data, errors = process.communicate(timeout=limit)
    except (OSError, subprocess.TimeoutExpired) as exc:
        if process:
            process.kill()
            process.communicate()
        raise CutError("Não consegui ler o vídeo. Tente de novo.") from exc
    if process.returncode:
        raise CutError("Não consegui ler o vídeo. Ele pode estar incompleto.") from RuntimeError(
            errors.decode("utf-8", "replace")[-600:])
    return data


def save_frame(root: Path, path: Path, position: float, look: Look = Look(), moment: float | None = None,
               spoken: str = "") -> Path:
    """Guarda o quadro deste instante em Fotos, com o mesmo giro, formato e filtro. Nunca sobrescreve.

    ``spoken``: a frase da legenda que está na tela.
    """
    root, path = Path(root).resolve(), Path(path).resolve()
    sources = sources_of(root, path, look.more)
    index, position = join.locate(sources, position)
    source = sources[index]
    facts = source.facts
    scratch = root / "Temp"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="corte_", dir=scratch) as work:
        done = replace(look, ratio="original", area=(), turns=0, flip=False) if len(sources) > 1 else look
        zoomed = bool(look.zoom) and any(seg.zoom and seg.source == index and seg.start <= position < seg.end
                                         for seg in plan_of(sources, [(0.0, _whole_length(sources))], look))
        chain = ",".join([_source_chain(root, sources, index, look, Path(work), zoomed),
                          *_look_filters(root, sources[0].size, done, Path(work)),
                          "scale=in_color_matrix=bt709:in_range=tv:out_range=pc:flags=accurate_rnd+full_chroma_int",
                          "format=rgb24"])
        position = min(max(0.0, position), max(0.0, facts["seconds"] - 1 / facts["rate"]))
        for at in (position, max(0.0, position - 0.5)):  # o som pode durar mais que a imagem
            data = _pipe(root, ["-ss", f"{at:.6f}", "-i", source.path, "-map", "0:V:0", "-vf", chain, "-frames:v", "1",
                                "-f", "image2pipe", "-c:v", "png", "-"], Path(work))
            if data:
                break
    if not data:
        raise CutError("Não consegui pegar esse momento do vídeo.")
    picture = io.BytesIO()
    with Image.open(io.BytesIO(data)) as frame:  # os textos que estão na tela neste momento entram na foto
        words = [item for item in look.texts if moment is not None and extra.visible(item, moment)]
        image = frame.convert("RGB")
        if look.stickers and moment is not None:
            image = stickers.put(image, look.stickers, moment)
        image = extra.written(image, words)
        if spoken:
            image = layers.over(image, spoken, look.caption_style)
        image.save(picture, "JPEG", quality=95, subsampling=0)
    folder = reels_places.photos(root, "Fotos")
    try:
        folder.mkdir(exist_ok=True)
        while True:
            target = folder / f"{reels_names.next_stem(folder, 'Foto')}.jpg"
            try:
                with target.open("xb") as output:
                    output.write(picture.getvalue())
                return target
            except FileExistsError:
                continue
    except OSError:
        raise CutError("Não consegui salvar a foto. Confira o espaço no disco.") from None


# ---------------------------------------------------------------- conferência
def check_cuts(root: Path, path: Path, pieces, more=()) -> list[tuple[float, float | None]]:
    """Pontos de corte que caem no meio de uma fala ou som forte: (tempo, silêncio perto ou None)."""
    root, path = Path(root), Path(path)
    sources = sources_of(root, path, more)
    if not any(source.facts["audio"] for source in sources):
        return []
    facts = {"seconds": _whole_length(sources)}
    pieces = clean_pieces(pieces, facts["seconds"])
    starts, ends = [a for a, _ in pieces], [b for _, b in pieces]
    borders = [source.offset for source in sources[1:]]  # onde um vídeo acaba e outro começa não é corte
    points = sorted({a for a in starts if a > 0.05 and not any(abs(a - b) < 0.02 for b in ends + borders)}
                    | {b for b in ends if b < facts["seconds"] - 0.05 and not any(abs(a - b) < 0.02 for a in starts + borders)})
    if not points:
        return []
    heard = _listen(root, path, more)
    if not heard:
        return []
    result = []
    for point in points:
        if not _talking(heard, point):
            continue  # pelo menos um lado está em silêncio: o corte pega na beirada
        middle = round(point * 100)
        best = None
        for offset in sorted(range(-60, 61), key=abs):
            if _silent(heard, middle + offset):
                # entra um pouco mais na pausa, para não raspar a palavra
                best, side = (middle + offset) / 100, 1 if offset > 0 else -1
                for extra in range(1, 7):
                    further = middle + offset + side * extra
                    if not (_silent(heard, further) and abs(further - middle) <= 60):
                        break
                    best = further / 100
                break
        result.append((point, best))
    return result


def sound_of(root: Path, sources) -> bytes:
    """O som dos vídeos, um depois do outro (silêncio onde não há): PCM 16 kHz, mono."""
    if len(sources) == 1:
        return _pipe(root, ["-i", sources[0].path, "-map", "0:a:0", "-af", "aresample=16000:async=1:first_pts=0",
                            "-ac", "1", "-f", "s16le", "-"])
    result = []
    for source in sources:
        size = round(source.seconds * 16000) * 2
        data = b""
        if source.facts["audio"]:
            data = _pipe(root, ["-i", source.path, "-map", "0:a:0", "-af", "aresample=16000:async=1:first_pts=0",
                                "-ac", "1", "-f", "s16le", "-"])
        result.append(data[:size].ljust(size, b"\0"))
    return b"".join(result)


def _listen(root: Path, path: Path, more=()):
    """Volume do som a cada 10 ms e o limite do que é fala; None quando não há pausas para achar."""
    data = sound_of(root, sources_of(root, path, more))
    samples = np.frombuffer(data, dtype=np.int16)
    step = 160  # 10 ms
    count = len(samples) // step
    if count < 20:
        return None
    power = np.concatenate([np.mean((samples[i * step:min(i + 5000, count) * step].reshape(-1, step) / 32768.0) ** 2,
                                    axis=1) for i in range(0, count, 5000)])  # em blocos, para vídeo longo
    level = 10 * np.log10(power + 1e-10)
    floor, speech = np.percentile(level, (10, 90))
    if speech - floor < 12 or speech < -50:  # som sempre igual (música, motor) ou quase mudo: não há pausa para achar
        return None
    return power, level, max(floor + max(9.0, 0.4 * (speech - floor)), -50.0)


def _talking(heard, point: float) -> bool:
    """Há som alto dos dois lados do ponto (80 ms para cada)."""
    power, _level, loud = heard
    middle = round(point * 100)

    def near(first, last):
        part = power[max(0, first):max(0, last)]
        return 10 * np.log10(part.mean() + 1e-10) if len(part) else -100.0

    return min(near(middle - 8, middle), near(middle, middle + 8)) >= loud


def _silent(heard, centre: int) -> bool:
    """Silêncio nos 120 ms em volta do instante ``centre`` (em centésimos de segundo)."""
    _power, level, loud = heard
    return 6 <= centre <= len(level) - 6 and level[centre - 6:centre + 6].max() < loud


def _small_frames(root: Path, path: Path, moment: float, chain: str, amount: int, folder: Path) -> np.ndarray:
    data = _pipe(root, ["-ss", f"{max(0.0, moment):.6f}", "-i", path, "-map", "0:V:0", "-vf",
                        f"{chain}scale=96:96,format=rgb24", "-frames:v", amount, "-fps_mode", "passthrough",
                        "-f", "rawvideo", "-"], folder)
    return np.frombuffer(data, dtype=np.uint8).reshape(-1, 96, 96, 3).astype(np.int16)


def check_saved(root: Path, path: Path, saved: Path, pieces, look: Look = Look(), offset: float = 0.0,
                whole: float | None = None, events=None) -> list[str]:
    """Confere o arquivo pronto: duração, imagem, som, emendas, passagens, legenda e figurinhas.

    Lista vazia = tudo certo. ``events``: a legenda do vídeo inteiro, quando foi salvo em partes.
    """
    root, path, saved = Path(root).resolve(), Path(path).resolve(), Path(saved).resolve()
    sources, made = paced(sources_of(root, path, look.more), look), _facts(root, saved)
    multi, rate = len(sources) > 1, sources[0].facts["rate"]
    pieces = clean_pieces(pieces, _whole_length(sources))
    parts = plan_of(sources, pieces, look)
    counts, cuts = [seg.frames for seg in parts], [seg.cut for seg in parts]
    total, problems = sum(counts), []
    if events is None:
        events = events_of(sources, pieces, look)
    begin_frame = round(offset * rate)
    spoken = [(max(0, a - begin_frame), min(total, b - begin_frame), text) for a, b, text in events]
    spoken = [item for item in spoken if item[1] > item[0]]
    if abs(made["seconds"] - total / rate) > 0.15:
        problems.append("a duração ficou diferente do esperado")
    out = layout(*sources[0].size, look)[:2]
    if _size(made["video"]) != out:
        problems.append("o tamanho da imagem ficou diferente do esperado")
    if bool(made["audio"]) != bool(any(s.facts["audio"] for s in sources) or look.music or look.voice
                                   or look.effects or look.speeches):
        problems.append("o som não está como no original")
    # Quadros logo depois e logo antes de cada emenda, comparados com o mesmo momento do original.
    soft = round(FADE * rate) + 1 if look.fade else 0
    samples, begin = [], 0
    for index, (seg, frames) in enumerate(zip(parts, counts)):
        head = join.overlap(look.transition, counts, rate, index, cuts)  # a passagem muda a imagem de propósito
        tail = (join.overlap(look.transition, counts, rate, index + 1, cuts) // 2
                if look.transition in join.DIP and index + 1 < len(parts) else 0)
        low = max(begin + 1 + head, soft)
        high = min(begin + frames - 3 - tail, total - 1 - soft)
        if low <= high:
            samples += [(n, seg, seg.end - (n - begin + 1) * seg.speed / rate if seg.back else
                             seg.start + (0 if seg.hold else (n - begin) * seg.speed / rate)) for n in {low, high}]
        begin += frames
    samples.sort(key=lambda item: item[0])
    if len(samples) > 8:
        picked = [samples[round(i * (len(samples) - 1) / 7)] for i in range(8)]
        for kind in (lambda seg: seg.hold, lambda seg: seg.speed != look.speed, lambda seg: seg.zoom):
            extra_one = next((item for item in samples if kind(item[1]) and item not in picked), None)
            if extra_one:
                picked.append(extra_one)
        samples = sorted(picked, key=lambda item: item[0])
    scratch = root / "Temp"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="corte_", dir=scratch) as work:
        work = Path(work)
        done = replace(look, ratio="original", area=(), turns=0, flip=False, short=0) if multi else look

        def chain_of(seg):
            return ",".join([_source_chain(root, sources, seg.source, look, work, seg.zoom),
                             *_look_filters(root, sources[0].size, done, work)]) + ","

        # Firmado, o quadro muda de lugar e é um pouco cortado: a comparação é feita com mais folga.
        tolerance = 14
        if look.steady:
            tolerance = 34
            crop = fx.steady_crop(look.steady)

        walking_where = follow_where(sources, pieces, look) if any(
            getattr(item, "follow", ()) for item in (*look.stickers, *look.texts)) else None

        def above(number):
            """Legenda, textos e figurinhas deste quadro, sozinhos."""
            now = offset + number / rate
            over = Image.new("RGBA", out, (0, 0, 0, 0))
            still = [item for item in look.stickers if not motion.moving(item)]
            if still:
                over = stickers.layer(still, out, now)
            for item in look.texts:
                if extra.visible(item, now) and not motion.moving(item):
                    over.alpha_composite(extra.layer(item, out))
            for item in (*look.stickers, *look.texts):
                if motion.moving(item) and item.start <= now < item.end and getattr(item, "kind", "") != "esconder":
                    over.alpha_composite(motion.layer(item, out, now, walking_where))
            for a, b, text in spoken:
                if a <= number < b:
                    over.alpha_composite(layers.written(text, look.caption_style, out))
            return over

        for number, source, moment in samples:
            got = _small_frames(root, saved, (number - 0.5) / rate, "", 1, work)
            # alguns quadros em volta: o corte pode arredondar meio quadro para qualquer lado
            chain = chain_of(source)
            if look.steady:
                chain += f"crop=iw*{1 - crop / 100:.3f}:ih*{1 - crop / 100:.3f},"
            wanted = _small_frames(root, sources[source.source].path, moment - (0.0 if source.hold else 0.1), chain,
                                   1 if source.hold else round(0.2 * rate) + 2, work)
            now = offset + number / rate
            if look.moves or look.imagefx:  # movimento e efeito mudam a imagem de propósito
                continue
            small = np.asarray(above(number).resize((96, 96)), dtype=np.float32)  # o que vai por cima também conta
            alpha = small[..., 3:] / 255
            wanted = (wanted * (1 - alpha) + small[..., :3] * alpha).astype(np.int16)
            seen = np.ones((96, 96), dtype=bool)
            boxes = []
            for item in look.insets:  # a telinha é outro vídeo
                if item.start - 2 / rate <= now < item.end + 2 / rate:
                    left, top, wide, high = inset.box_of(item, out)
                    boxes.append((left, top, left + wide, top + high))
            for item in look.stickers:  # o quadriculado é conferido à parte
                if item.kind == "esconder" and item.start - 2 / rate <= now < item.end + 2 / rate:
                    there = motion.placed(item, min(item.end - 1e-3, max(item.start, now)), walking_where)
                    box = stickers.box_of(there, out)
                    if motion.moving(item):
                        grow = box[2] - box[0]
                        box = (box[0] - grow // 2, box[1] - grow // 2, box[2] + grow // 2, box[3] + grow // 2)
                    boxes.append(box)
            for box in boxes:
                    seen[max(0, box[1] * 96 // out[1] - 1):box[3] * 96 // out[1] + 2,
                         max(0, box[0] * 96 // out[0] - 1):box[2] * 96 // out[0] + 2] = False
            if not len(got) or not len(wanted) or (seen.any()
                                                   and np.abs(wanted - got[0])[:, seen].mean(axis=(1, 2)).min() > tolerance):
                problems.append(f"a imagem em {_at(number / rate)} não bate com o original")
                break
        if not (look.steady or look.moves or look.imagefx or look.backwards):
            problems += _check_transitions(root, saved, look, parts, counts, sources, chain_of, rate, work, above)
    plain = replace(look, texts=tuple(i for i in look.texts if not motion.moving(i)),
                    stickers=tuple(i for i in look.stickers if not motion.moving(i)))
    problems += _check_texts(root, saved, plain, offset, total, rate)
    problems += _check_captions(root, saved, look, spoken, out, rate)
    if not look.insets:  # com telinha por cima, a figurinha pode estar coberta de propósito
        problems += _check_stickers(root, saved, plain, offset, total, rate, out, spoken)
    if made["audio"]:
        problems += _check_added(root, saved, look, offset, whole or total / rate)
    return problems


def _at(seconds: float) -> str:
    return f"{int(seconds // 60)}:{seconds % 60:04.1f}".replace(".", ",")


def _full_frame(root: Path, saved: Path, number: int, rate: int):
    data = _pipe(root, ["-ss", f"{max(0.0, (number - 0.5) / rate):.6f}", "-i", saved, "-map", "0:V:0", "-vf",
                        "scale=in_color_matrix=bt709:in_range=tv:out_range=pc:flags=accurate_rnd+full_chroma_int,"
                        "format=rgb24", "-frames:v", "1", "-f", "image2pipe", "-c:v", "png", "-"])
    if not data:
        return None
    with Image.open(io.BytesIO(data)) as frame:
        return frame.convert("RGB")


def _check_transitions(root, saved, look: Look, parts, counts, sources, chain_of, rate: int, work: Path,
                       above) -> list[str]:
    """A passagem escolhida apareceu mesmo nas emendas. O que está por cima (legenda, figurinha) não conta."""
    if look.transition == "seca":
        return []

    def bare(number):
        over = above(number)
        seen = np.array(over.getchannel("A").resize((96, 96))) < 8
        for item in look.stickers:  # o quadriculado muda a imagem ali
            if item.kind == "esconder":
                box = stickers.box_of(item, over.size)
                seen[max(0, box[1] * 96 // over.height - 1):box[3] * 96 // over.height + 2,
                     max(0, box[0] * 96 // over.width - 1):box[2] * 96 // over.width + 2] = False
        return seen
    begin, checked = 0, 0
    for index, frames in enumerate(counts):
        span = join.overlap(look.transition, counts, rate, index, [seg.cut for seg in parts])
        seen = bare(begin) if span >= 6 and checked < 3 else None
        if seen is not None and seen.sum() > 2000:
            checked += 1
            got = _small_frames(root, saved, (begin - 0.5) / rate, "", 1, work)
            if look.transition in join.DIP:
                level = got[0][seen].mean() if len(got) else -1
                if not (0 <= level < 45 if look.transition == "escurecer" else level > 205):
                    return [f"a passagem em {_at(begin / rate)} não apareceu"]
            else:
                seg = parts[index]
                previous = _small_frames(root, saved, (begin - 1.5) / rate, "", 1, work)
                fresh = _small_frames(root, sources[seg.source].path, seg.start, chain_of(seg), 1, work)
                seen &= bare(begin - 1)
                # logo no começo da passagem, o quadro ainda é o anterior e não o novo
                if len(got) and len(previous) and len(fresh) and np.abs(previous - fresh)[0][seen].mean() > 20 \
                        and np.abs(got[0] - previous[0])[seen].mean() > np.abs(got[0] - fresh[0])[seen].mean():
                    return [f"a passagem em {_at(begin / rate)} não apareceu"]
        begin += frames
    return []


def _matches(frame, words: Image.Image) -> bool:
    got = np.asarray(frame, dtype=np.int16)
    words = np.asarray(words, dtype=np.int16)
    solid = words[..., 3] > 250
    return solid.sum() <= 20 or np.abs(got[solid] - words[..., :3][solid]).mean() <= 45


def _check_captions(root, saved, look: Look, spoken, out, rate: int) -> list[str]:
    """Algumas frases, espalhadas pelo vídeo, estão mesmo na tela na hora certa."""
    usable = [item for item in spoken if item[1] - item[0] >= 3]
    if look.fade:
        edge = round(FADE * rate) + 1
        total = max((b for _, b, _ in usable), default=0)
        usable = [item for item in usable if item[0] >= edge and item[1] <= total - edge]
    if len(usable) > 5:
        usable = [usable[round(i * (len(usable) - 1) / 4)] for i in range(5)]
    for a, b, text in usable:
        number = (a + b) // 2
        frame = _full_frame(root, saved, number, rate)
        words = layers.written(text, look.caption_style, out)
        if frame is None or frame.size != words.size or not _matches(frame, words):
            return [f"a legenda em {_at(number / rate)} não apareceu"]
    return []


def _check_stickers(root, saved, look: Look, offset: float, total: int, rate: int, out, spoken=()) -> list[str]:
    for index, item in enumerate(look.stickers):
        first, last = max(0.0, item.start - offset), min(total / rate, item.end - offset)
        if last - first < 3 / rate:
            continue
        if item.kind == "esconder":
            box = stickers.box_of(item, out)
            # primeiro, meio e último quadro do tempo escolhido
            for number in (math.ceil(first * rate), round((first + last) / 2 * rate), math.ceil(last * rate) - 1):
                if look.fade and not FADE * rate < number < total - FADE * rate:
                    continue
                frame = _full_frame(root, saved, max(0, min(total - 1, number)), rate)
                if frame is None:
                    return ["não consegui conferir o que foi escondido"]
                blocks = np.asarray(stickers.hidden(frame, item).crop(box), dtype=np.int16)
                if np.abs(np.asarray(frame.crop(box), dtype=np.int16) - blocks).mean() > 9:
                    return [f"o “Esconder” em {_at(number / rate)} não cobriu"]
        else:
            if look.fade:
                first, last = max(first, FADE), min(last, total / rate - FADE)
                if last - first < 2 / rate:
                    continue
            number = min(total - 1, round((first + last) / 2 * rate))
            frame = _full_frame(root, saved, number, rate)
            alone = stickers.layer((item,), out)
            above = stickers.layer(look.stickers[index + 1:], out, offset + number / rate)  # o que está por cima não conta
            for other in look.texts:
                if extra.visible(other, offset + number / rate):
                    above.alpha_composite(extra.layer(other, out))
            for begin, end, text in spoken:
                if begin <= number < end:
                    above.alpha_composite(layers.written(text, look.caption_style, out))
            alone.paste((0, 0, 0, 0), (0, 0), above.getchannel("A").point(lambda value: 255 if value > 20 else 0))
            if frame is None or not _matches(frame, alone):
                return ["uma figurinha não apareceu"]
    return []


def _check_texts(root: Path, saved: Path, look: Look, offset: float, total: int, rate: int) -> list[str]:
    """Cada texto está mesmo desenhado no meio do tempo dele."""
    for item in look.texts:
        first, last = max(0.0, item.start - offset), min(total / rate, item.end - offset)
        if look.fade:
            first, last = max(first, FADE), min(last, total / rate - FADE)
        if not item.content.strip() or last - first < 2 / rate:
            continue
        number = min(total - 1, round((first + last) / 2 * rate))
        data = _pipe(root, ["-ss", f"{max(0.0, (number - 0.5) / rate):.6f}", "-i", saved, "-map", "0:V:0", "-vf",
                            "scale=in_color_matrix=bt709:in_range=tv:out_range=pc:flags=accurate_rnd+full_chroma_int,"
                            "format=rgb24", "-frames:v", "1", "-f", "image2pipe", "-c:v", "png", "-"])
        if not data:
            return ["não consegui conferir o texto"]
        with Image.open(io.BytesIO(data)) as frame:
            got = np.asarray(frame.convert("RGB"), dtype=np.int16)
        words = np.asarray(extra.layer(item, (got.shape[1], got.shape[0])), dtype=np.int16)
        solid = words[..., 3] > 250
        if solid.sum() > 20 and np.abs(got[solid] - words[..., :3][solid]).mean() > 45:
            return [f"o texto “{item.content.strip()[:20]}” não apareceu"]
    return []


def _check_added(root: Path, saved: Path, look: Look, offset: float, whole: float) -> list[str]:
    """A música e a narração estão mesmo dentro do som salvo."""
    def heard(path, begin=0.0, loop=()):
        data = _pipe(root, [*loop, "-ss", f"{begin:.6f}", "-t", "30", "-i", path, "-map", "0:a:0", "-ac", "1",
                            "-ar", "8000", "-f", "f32le", "-"])
        return np.frombuffer(data, dtype=np.float32)

    made, problems = None, []
    length = _facts(root, saved)["seconds"]
    for items, name in ((look.speeches, "uma fala que você colocou"), (look.effects, "um efeito de som")):
        for item in items:
            first = item.start - offset
            span = min(extra.wav_seconds(item.path), length - max(0.0, first))
            if not item.volume or first < -0.01 or span < 0.04:
                continue
            made = heard(saved) if made is None else made
            piece = made[int(first * 8000):int((first + span) * 8000)]
            added = heard(item.path)[:len(piece)]
            chance = extra.presence(piece, added[::-1])
            found = extra.presence(piece, added)
            if len(added) and found < .08 * item.volume / 100 and found < 2 * chance + .005:
                problems.append(f"{name} não apareceu no som")
                break
    if look.voice and look.voice.volume:
        made = heard(saved)
        voice = heard(look.voice.path, offset)
        if len(voice) and extra.presence(made, voice) < .15 * look.voice.volume / 100:
            problems.append("a sua voz não apareceu no som")
    if look.effects or look.speeches or look.music or look.voice:
        made = heard(saved) if made is None else made
        if len(made) and np.abs(made).max() > 1.05:
            problems.append("o som ficou estourado")
    if look.music and look.music.volume:
        made = heard(saved) if made is None else made
        length = _facts_sound(root, look.music.path)
        start = offset % length if length else 0.0
        music = heard(look.music.path, start, ("-stream_loop", "-1"))
        if look.music.fade:  # longe das pontas, onde o volume sobe e desce
            skip = int(8000 * min(1.5, whole / 3))
            made_part, music = made[skip:-skip or None], music[skip:]
        else:
            made_part = made
        music = music[:len(made_part)]
        found = extra.presence(made_part, music)
        # A mesma música de trás para frente diz quanto seria coincidência.
        chance = extra.presence(made_part, music[::-1])
        if len(music) and found < .08 * look.music.volume / 100 and found < 2 * chance + .005:
            problems.append("a música não apareceu no som")
    return problems


def _facts_sound(root: Path, path: Path) -> float:
    try:
        return float(json.loads(_run([_tools(root) / "ffprobe.exe", "-v", "error", "-show_format", "-of", "json",
                                      path], timeout=60).stdout)["format"]["duration"])
    except (KeyError, ValueError):
        return 0.0


def sound_length(root: Path, path: Path) -> float:
    """Duração de um arquivo de música; erro com mensagem pronta quando ele não tem som."""
    data = json.loads(_run([_tools(root) / "ffprobe.exe", "-v", "error", "-show_streams", "-show_format", "-of",
                            "json", path], timeout=60).stdout)
    if not any(stream["codec_type"] == "audio" for stream in data["streams"]):
        raise CutError("Esse arquivo não tem som.")
    return float(data["format"].get("duration") or 0)


def find_pauses(root: Path, path: Path, strength: str, more=()) -> list[tuple[float, float]] | None:
    """Silêncios longos para tirar; None quando não dá para achar pausas (sem som ou música contínua)."""
    sources = sources_of(root, path, more)
    if not any(source.facts["audio"] for source in sources):
        return None
    return extra.pauses(_listen(Path(root), Path(path), more), _whole_length(sources), strength)
