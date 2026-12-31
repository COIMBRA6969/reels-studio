#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Edicao automatica OFFLINE de Reels no Windows, usando Whisper e FFmpeg.

Instale com Python 3.11:
    py -3.11 -m pip install --upgrade openai-whisper
Instale tambem FFmpeg/ffprobe com libass e libx264 no PATH.
Disponibilize previamente D:\\Reels\\Modelos\\small.pt ou base.pt.
Execute:
    py -3.11 D:\\Reels\\editar_reels.py

MP4/MOV soltos em Brutos sao editados separadamente. Para montar um Reel com
varias partes, crie uma pasta em Brutos e coloque as partes MP4/MOV nela.
Exemplo: Brutos/Meu Reel/01.mp4, 02.mp4, 03.mp4 -> Prontos/Meu Reel_EDITADO.mp4.
A pasta com as partes vai inteira para Processados depois da validacao.
Use --entrada "Meu Reel" para processar apenas essa pasta ou um video pelo nome.
Use --sem-fala para unir os takes completos, sem Whisper, legendas ou zoom.
--trilha "D:\\Musicas\\trilha.mp3" adiciona musica local. Com fala, a musica fica
ao fundo e baixa automaticamente durante a voz; sem fala, substitui o original.
--volume-musica ajusta a trilha de 1 a 100% (padroes: com fala 18%, sem fala 100%).
--enquadramento inteiro preserva as bordas sobre fundo desfocado, sem zoom de corte.
--legenda-dinamica destaca a palavra falada e ajusta legendas longas.
--cortes recebe um JSON absoluto fora do grupo e requer --entrada. Exemplo:
{"001.mov": {"inicio": 1.2, "fim": 8.5}, "002.mp4": {"inicio": 0, "fim": null}}.
Fotos podem ser misturadas aos videos: 3s por foto, ou a duracao da cena da
referencia. --partes-visuais recebe uma lista JSON de nomes de partes mudas,
fora do grupo e com --entrada; essas partes nao passam por transcricao.
--nivelar-audio ativa nivelamento e limitacao de picos somente no modo com fala.
--reduzir-ruido limpa a voz localmente com DeepFilterNet antes da transcricao
e da montagem, preservando a duracao e a origem temporal do audio.
--perfil-referencia recebe um JSON local com scene_seconds e framing (cover/fit).
Sem fala, limita cada take a cena correspondente; com fala, preserva palavras
e usa o ritmo nos respiros e nas mudancas visuais entre palavras. Enquadramento
explicito e cortes na batida prevalecem sobre as sugestoes da referencia.

Nenhum dado e enviado a servidores. Nao usa API nem baixa modelos na execucao.
Timestamps do Whisper sao estimativas, nao alinhamento fonetico garantido.
Temporarios de video sao lossless e podem ocupar bastante espaco em disco.
Rotacao de camera e aplicada pelo FFmpeg. HDR HLG/PQ identificado nas tags e
convertido para SDR BT.709; videos sem transferencia identificada usam SDR.
"""

from __future__ import annotations

import argparse
from bisect import bisect_right
from collections import Counter, deque
from collections.abc import Callable
import contextlib
import json
import logging
from logging.handlers import RotatingFileHandler
import math
from numbers import Real
import os
from pathlib import Path
from queue import Empty, Full, Queue
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from threading import Event, Thread
import time
from dataclasses import dataclass, replace
from fractions import Fraction
from functools import lru_cache
import gc
from uuid import uuid4
import wave

# Antes de qualquer numpy/torch: menos memória parada e devolução imediata do que não é mais usado.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("MIMALLOC_PURGE_DELAY", "0")


_HERE = Path(__file__).resolve().parent
ROOT = _HERE.parent if _HERE.name == "Aplicativo" else Path(r"D:\Reels")  # pasta onde o app foi instalado
WIDTH, HEIGHT, FPS, SAMPLE_RATE = 1080, 1920, 30, 48000
DEFAULT_RESOLUTION = "1080p"
EXPORT_RESOLUTIONS = {DEFAULT_RESOLUTION: (WIDTH, HEIGHT), "4k": (2160, 3840)}
PADDING, MAX_PAUSE = 0.08, 0.35
VIDEO_SUFFIXES = frozenset({".mp4", ".mov"})
PHOTO_SECONDS = 3.0
LOG = logging.getLogger("reels")


def export_dimensions(resolution: str) -> tuple[int, int]:
    if not isinstance(resolution, str) or resolution not in EXPORT_RESOLUTIONS:
        raise ValueError("Escolha a resolução Full HD (1080p) ou 4K.")
    return EXPORT_RESOLUTIONS[resolution]


@dataclass(frozen=True)
class Word:
    start: float
    end: float
    text: str


@dataclass(frozen=True)
class Clip:
    start: float
    frames: int
    words: tuple[int, ...]
    source_end: float | None = None

    @property
    def duration(self) -> float:
        return self.frames / FPS

    @property
    def end(self) -> float:
        return self.source_end if self.source_end is not None else self.start + self.duration


def run(command: list[str], *, cwd: Path | None = None,
        timeout: float = 14400) -> str:
    """Sem shell: espacos, acentos e metacaracteres nao viram comandos."""
    options = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    process = subprocess.Popen(
        [str(value) for value in command], cwd=cwd,
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, encoding="utf-8", errors="replace", **options,
    )
    try:
        out, err = process.communicate(timeout=timeout)
    except BaseException:
        process.kill()
        process.communicate()
        raise
    if process.returncode:
        raise RuntimeError(
            f"{Path(command[0]).name} falhou (codigo {process.returncode}):\n{err[-10000:]}"
        )
    return out


def _ffmpeg_command(binary: str, args: list[str]) -> list[str]:
    return [binary, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
            "-filter_threads", "2", "-filter_complex_threads", "2", *args]


def ffmpeg(binary: str, args: list[str], *, cwd: Path | None = None) -> str:
    return run(_ffmpeg_command(binary, args), cwd=cwd)


def _progress_record(values: list) -> None:
    try:
        print("REELS_PROGRESS " + json.dumps(values, allow_nan=False), flush=True)
    except (OSError, ValueError):
        # Fechar a interface/leitor nao deve corromper uma exportacao valida.
        pass


def run_render_progress(command: list[str], total_frames: int, *,
                        cwd: Path | None = None, timeout: float = 14400,
                        report: Callable[[int, int], None] | None = None) -> None:
    """Drena os dois pipes em paralelo, com timeout independente dos leitores."""
    if type(total_frames) is not int or total_frames <= 0 or not number(timeout) or timeout <= 0:
        raise ValueError("Contagem de quadros/timeout inválidos para acompanhar a exportação.")
    options = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    process = subprocess.Popen([str(value) for value in command], cwd=cwd, stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, encoding="utf-8", errors="replace", **options)
    updates = Queue(maxsize=16)
    errors = deque(maxlen=4)
    output_done = Event()

    def read_output():
        frame = None
        try:
            for line in process.stdout:
                key, separator, value = line.strip().partition("=")
                if not separator:
                    continue
                if key == "frame":
                    try:
                        frame = max(0, int(value))
                    except ValueError:
                        continue
                elif key == "progress" and frame is not None:
                    # Conservar a atualizacao mais recente caso stdout do app
                    # esteja ocupado; nenhum leitor segura os pipes do FFmpeg.
                    try:
                        updates.put_nowait(min(total_frames, frame))
                    except Full:
                        with contextlib.suppress(Empty):
                            updates.get_nowait()
                        with contextlib.suppress(Full):
                            updates.put_nowait(min(total_frames, frame))
        finally:
            output_done.set()

    def read_errors():
        for chunk in iter(lambda: process.stderr.read(4096), ""):
            errors.append(chunk)

    readers = [Thread(target=read_output, daemon=True), Thread(target=read_errors, daemon=True)]
    deadline = time.monotonic() + timeout
    previous = -1
    try:
        for reader in readers:
            reader.start()
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(command, timeout)
            try:
                frame = updates.get(timeout=min(.2, remaining))
            except Empty:
                pass
            else:
                # Contagem real do encoder, monotona mesmo se vier um bloco
                # atrasado. Nao fabricamos 100% quando o processo termina.
                if frame > previous:
                    if report is None:
                        _progress_record(["render", frame, total_frames])
                    else:
                        report(frame, total_frames)
                    previous = frame
            if process.poll() is not None and output_done.is_set() and updates.empty():
                break
        process.wait(timeout=max(.1, deadline - time.monotonic()))
    except BaseException:
        process.kill()
        process.wait()
        raise
    finally:
        for reader in readers:
            if reader.ident is not None:
                reader.join(timeout=5)
        process.stdout.close()
        process.stderr.close()
    if process.returncode:
        raise RuntimeError(f"{Path(command[0]).name} falhou (codigo {process.returncode}):\n"
                           + "".join(errors)[-10000:])


def _with_live_view(args: list[str], folder: Path) -> list[str]:
    """Acrescenta miniaturas numeradas do que esta sendo exportado, para a tela.

    O arquivo final recebe os mesmos quadros e opcoes. Arquivos numerados evitam
    disputar com o aplicativo a leitura de um unico arquivo no Windows.
    """
    args = [str(value) for value in args]
    try:
        where = args.index("-filter_complex") + 1
        length = args[len(args) - 1 - args[::-1].index("-t") + 1]
    except ValueError:
        return args
    if args[where].count("[v]") != 1 or not folder.is_dir():
        return args
    args[where] = args[where].replace("[v]", "[aovivo0]") + (
        ";[aovivo0]split[v][aovivo1];[aovivo1]fps=4,scale=360:-2:flags=fast_bilinear,format=yuvj420p[aovivo]")
    return [*args, "-map", "[aovivo]", "-an", "-t", length, "-c:v", "mjpeg", "-q:v", "5", "-threads", "1",
            "-f", "image2", str(folder).replace("%", "%%").replace("\\", "/") + "/aovivo_%06d.jpg"]


def ffmpeg_render_progress(binary: str, args: list[str], total_frames: int, *,
                           cwd: Path | None = None, timeout: float = 14400,
                           report: Callable[[int, int], None] | None = None, live: Path | None = None) -> None:
    """A mesma configuracao FFmpeg normal, com progresso real da exportacao."""
    live = live or (Path(os.environ["REELS_STUDIO_LIVE"]) if os.environ.get("REELS_STUDIO_LIVE") else None)

    def export(chosen: list[str]) -> None:
        command = _ffmpeg_command(binary, ["-progress", "pipe:1", "-stats_period", "0.5", "-nostats", *chosen])
        run_render_progress(command, total_frames, cwd=cwd, timeout=timeout, report=report)

    if live is not None:
        try:
            return export(_with_live_view(args, live))
        except RuntimeError:
            LOG.warning("A prévia ao vivo falhou; exportando sem ela.")
    export(args)


def probe(binary: str, path: Path, *, count: bool = False) -> dict:
    args = [binary, "-v", "error"]
    if count:
        args += ["-count_frames"]
    return json.loads(run(args + ["-show_streams", "-show_format", "-of", "json", str(path)]))


def stream(info: dict, kind: str) -> dict:
    for item in info.get("streams", []):
        if item.get("codec_type") == kind and not item.get("disposition", {}).get("attached_pic"):
            return item
    raise ValueError(f"Arquivo sem stream de {kind} utilizavel.")


def number(value: object) -> bool:
    # O alinhamento do Whisper pode retornar timestamps como escalares NumPy.
    return isinstance(value, Real) and not isinstance(value, bool) and math.isfinite(value)


def checked_reference_profile(value: object) -> dict:
    """Dados locais limitados; nenhum nome de filtro/comando vem do JSON."""
    if (not isinstance(value, dict) or not isinstance(value.get("framing"), str)
            or value.get("framing") not in {"cover", "fit"}):
        raise ValueError("O perfil de referência precisa de framing cover ou fit.")
    seconds = value.get("scene_seconds")
    if (not isinstance(seconds, list) or len(seconds) > 48
            or any(not number(item) or not 0.2 <= item <= 120 for item in seconds)):
        raise ValueError("scene_seconds deve conter até 48 durações finitas de 0,2 a 120 segundos.")
    profile = {"scene_seconds": [float(item) for item in seconds], "framing": value["framing"]}
    if "reference_seconds" in value:
        duration = value["reference_seconds"]
        if not number(duration) or not 0 < duration <= 120:
            raise ValueError("reference_seconds deve ser uma duração finita maior que zero e até 120 segundos.")
        profile["reference_seconds"] = float(duration)
    return profile


def read_reference_profile(path: Path) -> dict:
    if str(path).startswith("\\\\"):
        raise ValueError("O perfil de referência deve ser um JSON salvo neste computador.")
    path = Path(path).resolve(strict=True)
    if not path.is_file():
        raise ValueError("O perfil de referência não é um arquivo JSON local.")
    with path.open("rb") as handle:
        payload = handle.read(65537)
    if len(payload) > 65536:
        raise ValueError("O perfil de referência excede o limite de 64 KiB.")
    return checked_reference_profile(json.loads(payload.decode("utf-8-sig")))


def reference_pause_limit(profile: dict) -> float:
    values = sorted(profile["scene_seconds"])
    if not values:
        return MAX_PAUSE
    middle = len(values) // 2
    median = (values[middle] + values[~middle]) / 2
    # Somente pausas sem palavras sao removidas. Mantem pelo menos os dois
    # respiros de 80 ms; referencias rapidas podem encurtar gaps de 200-350 ms.
    return min(MAX_PAUSE, max(0.20, median * 0.14))


def media_duration(info: dict) -> float:
    duration = float(info.get("format", {}).get("duration", 0))
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("Nao foi possivel determinar a duracao do video.")
    return duration


def clear_leftovers(temporary: Path, output: Path) -> None:
    """Sobras de uma edicao interrompida (PC desligado). Chame so dentro da trava.

    Apenas nomes gerados por este motor: nenhum arquivo do usuario coincide.
    """
    with contextlib.suppress(OSError):
        for item in temporary.iterdir():
            if re.fullmatch(r"reel_[a-z0-9_]{8}", item.name) and item.is_dir() and not item.is_symlink():
                shutil.rmtree(item, ignore_errors=True)
    with contextlib.suppress(OSError):
        for item in output.iterdir():
            if re.fullmatch(r"\.[0-9a-f]{32}\.partial\.mp4", item.name) and item.is_file():
                with contextlib.suppress(OSError):
                    item.unlink()


def preflight() -> tuple[str, str]:
    encoder, inspector = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not encoder or not inspector:
        raise RuntimeError("Instale FFmpeg e ffprobe no PATH; reabra o PowerShell depois.")
    filters = run([encoder, "-hide_banner", "-filters"])
    if not re.search(r"^\s*\S+\s+ass\s", filters, re.MULTILINE):
        raise RuntimeError("Este FFmpeg nao possui filtro ass/libass. Instale uma build completa.")
    encoders = run([encoder, "-hide_banner", "-encoders"])
    for name in ("libx264", "aac", "pcm_s16le"):
        if not re.search(rf"^\s*\S+\s+{name}\s", encoders, re.MULTILINE):
            raise RuntimeError(f"FFmpeg sem encoder obrigatorio: {name}.")
    return encoder, inspector


@lru_cache(maxsize=8)
def filter_names(encoder: str) -> frozenset[str]:
    listing = run([encoder, "-hide_banner", "-filters"])
    return frozenset(re.findall(r"^\s*\S+\s+(\w+)\s", listing, re.MULTILINE))


def color_conversion(encoder: str, video: dict, name: str) -> str:
    """Normaliza cor real e tags antes de concatenar SDR e HDR de cameras."""
    transfers = {"bt709": 1, "gamma22": 4, "bt470m": 4, "gamma28": 5, "bt470bg": 5,
                 "smpte170m": 6, "smpte240m": 7, "linear": 8, "log100": 9,
                 "log316": 10, "iec61966-2-4": 11, "iec61966-2-1": 13,
                 "bt2020-10": 14, "bt2020-12": 15, "smpte2084": 16, "arib-std-b67": 18}
    primaries = {"bt709": 1, "bt470m": 4, "bt470bg": 5, "smpte170m": 6,
                 "smpte240m": 7, "film": 8, "bt2020": 9, "smpte428": 10,
                 "smpte431": 11, "smpte432": 12, "jedec-p22": 22, "ebu3213": 22}
    matrices = {"gbr": 0, "rgb": 0, "bt709": 1, "fcc": 4, "bt470bg": 5,
                "smpte170m": 6, "smpte240m": 7, "ycgco": 8, "bt2020nc": 9,
                "bt2020c": 10, "chroma-derived-nc": 12, "chroma-derived-c": 13, "ictcp": 14}
    transfer_name = str(video.get("color_transfer", "unknown"))
    hdr = transfer_name in {"smpte2084", "arib-std-b67"}
    transfer = transfers.get(transfer_name, 1)
    primary = primaries.get(str(video.get("color_primaries")), 9 if hdr else 1)
    pixel_format = str(video.get("pix_fmt", ""))
    rgb = any(marker in pixel_format for marker in ("rgb", "bgr", "gbr"))
    matrix = matrices.get(str(video.get("color_space")), 0 if rgb else (9 if primary == 9 else 1))
    color_range = str(video.get("color_range", "unknown"))
    full_range = color_range in {"pc", "jpeg", "full"} or (
        color_range not in {"tv", "mpeg", "limited"} and (rgb or pixel_format.startswith("yuvj")))
    input_range = "full" if full_range else "limited"
    available = filter_names(encoder)
    finish = ("format=yuv420p,setparams=range=limited:color_primaries=bt709:"
              "color_trc=bt709:colorspace=bt709,sidedata=mode=delete")
    if transfer_name not in transfers:
        LOG.warning("%s: transferencia de cor ausente/desconhecida; assumindo SDR BT.709.", name)
    if hdr:
        if not {"zscale", "tonemap"} <= available:
            raise RuntimeError("Video HDR requer os filtros zscale e tonemap. Use a build completa do FFmpeg.")
        LOG.info("Convertendo HDR %s para SDR BT.709... %s", transfer_name, name)
        # O tone mapping opera em RGB linear float. 100 nits e a referencia SDR;
        # o pico vem dos metadados estaticos/base HDR, sem grading dinamico Dolby Vision.
        return (f"zscale=pin={primary}:tin={transfer}:min={matrix}:rin={input_range}:"
                "p=bt709:t=linear:m=gbr:r=full:npl=100,format=gbrpf32le,"
                "tonemap=tonemap=hable:desat=0,"
                "zscale=pin=bt709:tin=linear:min=gbr:rin=full:p=bt709:t=bt709:"
                "m=bt709:r=limited:dither=error_diffusion," + finish)
    if "zscale" in available:
        return (f"zscale=pin={primary}:tin={transfer}:min={matrix}:rin={input_range}:"
                "p=bt709:t=bt709:m=bt709:r=limited:dither=error_diffusion," + finish)
    # Builds antigas continuam aceitando SDR comum; nao fingimos tone mapping HDR.
    return (f"scale=in_range={input_range}:out_range=tv:out_color_matrix=bt709," + finish)


def signature(path: Path) -> tuple[int, int]:
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns


def natural_name(path: Path) -> tuple:
    name = path.name.casefold()
    chunks = tuple(int(chunk) if chunk.isascii() and chunk.isdigit() else chunk
                   for chunk in re.split(r"([0-9]+)", name))
    return chunks, name, path.name


def is_link(path: Path) -> bool:
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


@lru_cache(maxsize=1)
def photo_tools():
    # A API principal continua importavel por loaders de testes/automacoes que
    # nao adicionam a pasta do script a sys.path. Pillow so entra ao abrir foto.
    try:
        from reels_photos import PHOTO_SUFFIXES, normalize_photo
    except ModuleNotFoundError as error:
        if error.name != "reels_photos":
            raise
        from importlib.util import module_from_spec, spec_from_file_location
        path = Path(__file__).with_name("reels_photos.py")
        spec = spec_from_file_location("reels_photos", path)
        if spec is None or spec.loader is None:
            raise RuntimeError("O suporte a fotos precisa ser instalado no Reels Studio.")
        module = module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        PHOTO_SUFFIXES, normalize_photo = module.PHOTO_SUFFIXES, module.normalize_photo
    return frozenset(PHOTO_SUFFIXES), normalize_photo


def is_photo(path: Path) -> bool:
    return path.suffix.casefold() not in VIDEO_SUFFIXES and path.suffix.casefold() in photo_tools()[0]


def is_media(path: Path) -> bool:
    return path.suffix.casefold() in VIDEO_SUFFIXES or is_photo(path)


def source_parts(source: Path) -> list[Path]:
    if is_link(source):
        raise ValueError(f"Use arquivos e pastas locais em Brutos: {source.name}")
    if source.is_file():
        if not is_media(source):
            raise ValueError(f"Formato de mídia não suportado: {source.name}")
        return [source]
    parts = []
    for item in source.iterdir():
        if is_link(item) or not item.is_file():
            raise ValueError(f"A pasta {source.name} deve conter apenas vídeos e fotos, sem subpastas ou atalhos.")
        if item.name.casefold() in {"desktop.ini", "thumbs.db"}:
            continue
        if is_media(item):
            parts.append(item)
        else:
            raise ValueError(f"Remova {item.name} de {source.name}; deixe na pasta apenas vídeos e fotos.")
    if not parts:
        raise ValueError(f"A pasta {source.name} não contém vídeos ou fotos.")
    return sorted(parts, key=natural_name)


def output_name(source: Path) -> str:
    name = source.name if source.is_dir() else source.stem
    return f"{name}_EDITADO.mp4"


def select_jobs(folder: Path, name: str | None = None) -> list[Path]:
    """Seleciona somente uma entrada direta de Brutos quando solicitado."""
    if name is None:
        return sorted((p for p in folder.iterdir()
                       if p.is_dir() or (p.is_file() and is_media(p))),
                      key=natural_name)
    # Valida independentemente do SO para bloquear caminhos Windows e POSIX,
    # unidades, streams NTFS e nomes que o Windows normalizaria para outro alvo.
    if (not name or name in {".", ".."} or name != name.rstrip(" .")
            or re.search(r'[<>:"/\\|?*\x00-\x1f]', name)):
        raise ValueError("--entrada deve ser apenas o nome de um vídeo, foto ou pasta diretamente em Brutos.")
    source = folder / name
    if not source.exists():
        raise FileNotFoundError(f"Entrada nao encontrada em Brutos: {name}")
    if is_link(source) or source.resolve().parent != folder.resolve():
        raise ValueError("--entrada aceita somente arquivos e pastas locais, sem atalhos ou junctions.")
    if not source.is_dir() and not (source.is_file() and is_media(source)):
        raise ValueError("--entrada deve identificar uma pasta de partes, um vídeo ou uma foto.")
    return [source]


def video_duration(info: dict) -> float:
    """Duracao da imagem, sem estender um take por causa de audio mais longo."""
    video = stream(info, "video")
    try:
        duration = float(video.get("duration", 0))
    except (TypeError, ValueError):
        duration = 0.0
    if not math.isfinite(duration) or duration <= 0:
        try:
            duration = float(video["duration_ts"]) * float(Fraction(video["time_base"]))
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            duration = 0.0
    if not math.isfinite(duration) or duration <= 0:
        try:
            duration = float(video["nb_frames"]) / float(Fraction(video["avg_frame_rate"]))
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            duration = 0.0
    if not math.isfinite(duration) or duration <= 0:
        return media_duration(info)
    # O seek do FFmpeg usa o inicio do container como origem. Preserve tambem
    # um eventual atraso inicial da imagem em relacao a esse mesmo relogio.
    try:
        delay = float(video.get("start_time", 0)) - float(info.get("format", {}).get("start_time", 0))
    except (TypeError, ValueError):
        delay = 0.0
    return duration + max(0.0, delay if math.isfinite(delay) else 0.0)


def read_manual_cuts(path: Path, source: Path, inspector: str, *,
                     reference_profile: dict | None = None) -> dict[str, tuple[float, float]]:
    """Valida o manifesto inteiro antes de editar/arquivar qualquer take."""
    if not path.is_absolute():
        raise ValueError("--cortes requer o caminho absoluto de um arquivo JSON fora da pasta de partes.")
    manifest = path.resolve(strict=True)
    if not manifest.is_file() or str(manifest).startswith("\\\\"):
        raise ValueError("--cortes deve apontar para um arquivo JSON local.")
    if source.is_dir() and manifest.is_relative_to(source.resolve()):
        raise ValueError("Mantenha o JSON de --cortes fora da pasta de partes em Brutos.")

    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"Chave repetida no JSON de cortes: {key}")
            result[key] = value
        return result

    data = json.loads(manifest.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_object)
    if not isinstance(data, dict):
        raise ValueError("O JSON de cortes deve ser um objeto por nome de arquivo.")
    parts = {part.name.casefold(): part for part in source_parts(source)}
    positions = {name: index for index, name in enumerate(parts)}
    photo_plan = (photo_reference_plan(len(parts), reference_profile)
                  if all(is_photo(part) for part in parts.values()) else None)
    cuts: dict[str, tuple[float, float]] = {}
    for name, bounds in data.items():
        if not isinstance(name, str) or name.casefold() not in parts:
            raise ValueError(f"O JSON de cortes identifica uma parte inexistente: {name}")
        key = name.casefold()
        if key in cuts:
            raise ValueError(f"Mais de um corte foi informado para a mesma parte: {name}")
        if not isinstance(bounds, dict) or set(bounds) != {"inicio", "fim"}:
            raise ValueError(f"Use apenas inicio e fim no corte de {name}.")
        duration = ((photo_plan[0][positions[key]].duration if photo_plan is not None
                     else photo_duration(reference_profile, positions[key])) if is_photo(parts[key])
                    else video_duration(probe(inspector, parts[key])))
        start = bounds["inicio"]
        end = duration if bounds["fim"] is None else bounds["fim"]
        if not number(start) or not number(end) or not 0 <= start < end <= duration + 1e-7:
            raise ValueError(f"Corte invalido para {name}: use 0 <= inicio < fim <= {duration:.6f}s.")
        cuts[key] = (float(start), min(float(end), duration))
    return cuts


def read_visual_parts(path: Path, source: Path) -> frozenset[str]:
    if not path.is_absolute() or str(path).startswith("\\\\"):
        raise ValueError("--partes-visuais requer um JSON absoluto local fora da pasta de partes.")
    manifest = path.resolve(strict=True)
    if not manifest.is_file() or (source.is_dir() and manifest.is_relative_to(source.resolve())):
        raise ValueError("Mantenha o JSON de --partes-visuais fora da pasta de partes em Brutos.")
    with manifest.open("rb") as handle:
        payload = handle.read(65537)
    if len(payload) > 65536:
        raise ValueError("O JSON de --partes-visuais excede 64 KiB.")
    data = json.loads(payload.decode("utf-8-sig"))
    parts = {part.name.casefold() for part in source_parts(source)}
    if not isinstance(data, list) or any(not isinstance(name, str) or name.casefold() not in parts for name in data):
        raise ValueError("--partes-visuais deve listar apenas nomes de partes existentes, sem caminhos.")
    names = frozenset(name.casefold() for name in data)
    if len(names) != len(data):
        raise ValueError("O JSON de --partes-visuais repete o nome de uma parte.")
    return names


def read_words(result: dict, duration: float) -> list[Word]:
    words = []
    for segment in result.get("segments", []):
        for item in segment.get("words", []):
            a, b = item.get("start"), item.get("end")
            text = " ".join(str(item.get("word", "")).split())
            if not text or not number(a) or not number(b):
                continue
            a, b = max(0.0, float(a)), min(duration, float(b))
            if b > a:
                words.append(Word(a, b, text))
    words.sort(key=lambda w: (w.start, w.end))
    if not words:
        raise ValueError("Whisper nao encontrou palavras com timestamps validos.")
    return words


def build_clips(words: list[Word], duration: float, *,
                bounds: tuple[float, float] | None = None,
                max_pause: float = MAX_PAUSE) -> list[Clip]:
    """Preserva toda a fala e corta somente os gaps maiores que max_pause."""
    if not words or not number(duration) or duration <= 0:
        raise ValueError("Nao ha palavras/duracao validas para montar o video.")
    groups: list[list[int]] = []
    previous_end = 0.0
    for index, word in enumerate(words):
        if not groups or word.start - previous_end > max_pause + 1e-9:
            groups.append([])
        groups[-1].append(index)
        previous_end = max(previous_end, word.end)
    clips = []
    for group in groups:
        lower, upper = (0.0, duration) if bounds is None else bounds
        start = max(lower, words[group[0]].start - PADDING)
        end = min(upper, max(words[i].end for i in group) + PADDING)
        # Arredonda para cima para nao cortar a ultima consoante. No fim do
        # bruto, tpad/apad completam no maximo um quadro de imagem/silencio.
        frames = max(1, math.ceil((end - start) * FPS - 1e-8))
        # Um limite manual nunca le conteudo alem da borda; o excedente da
        # quantizacao para 30 fps e completado com tpad/apad na montagem.
        clips.append(Clip(start, frames, tuple(group), end if bounds is not None else None))
    return clips


def centiseconds(value: float) -> int:
    return max(0, int(math.floor(value * 100 + 0.5)))


def ass_time(value: float) -> str:
    hours, rest = divmod(centiseconds(value), 360000)
    minutes, rest = divmod(rest, 6000)
    seconds, fraction = divmod(rest, 100)
    return f"{hours}:{minutes:02d}:{seconds:02d}.{fraction:02d}"


def ass_text(text: str) -> str:
    # Impede que texto transcrito vire tags, comentarios ou comandos ASS.
    text = text.replace("\\", "／").replace("{", "(").replace("}", ")")
    return " ".join("".join(c for c in text if ord(c) >= 32).split())


def checked_caption_style(style: dict) -> dict:
    if not isinstance(style, dict):
        raise ValueError("O estilo da legenda deve ser um objeto JSON.")
    font = style.get("font")
    if (not isinstance(font, str) or not 1 <= len(font) <= 64 or not font.strip()
            or any(not (character.isalnum() or character in " -_.") for character in font)):
        raise ValueError("Nome de fonte inválido no estilo da legenda.")
    result = {"font": font}
    for field, low, high in (("size1080", 20, 240), ("scale_x", 45, 160),
                              ("outline1080", 0, 24), ("shadow1080", 0, 24)):
        value = style.get(field, 100 if field == "scale_x" else None)
        if not number(value) or not low <= value <= high:
            raise ValueError("Medida inválida no estilo da legenda.")
        result[field] = round(value) if field in {"size1080", "scale_x"} else float(value)
    for field in ("bold", "italic"):
        value = style.get(field)
        if type(value) is not bool:
            raise ValueError("Opção de fonte inválida no estilo da legenda.")
        result[field] = value
    for field in ("primary_rgb", "outline_rgb"):
        color = style.get(field)
        if (not isinstance(color, (tuple, list)) or len(color) != 3
                or any(type(value) is not int or not 0 <= value <= 255 for value in color)):
            raise ValueError("Cor inválida no estilo da legenda.")
        result[field] = tuple(color)
    center = style.get("center1080")
    if center is not None and (not isinstance(center, (tuple, list)) or len(center) != 2
                               or not all(number(value) for value in center)):
        raise ValueError("Posição inválida no estilo da legenda.")
    result["center1080"] = center
    return result


def read_caption_style(path: Path) -> dict:
    if not path.is_absolute() or str(path).startswith("\\\\"):
        raise ValueError("--estilo-legenda requer um JSON absoluto local.")
    with path.open("rb") as handle:
        payload = handle.read(8193)
    if len(payload) > 8192:
        raise ValueError("O JSON de --estilo-legenda excede 8 KiB.")
    return checked_caption_style(json.loads(payload.decode("utf-8-sig")))


def _ass_bgr(rgb: tuple[int, int, int]) -> str:
    red, green, blue = rgb
    return f"{blue:02X}{green:02X}{red:02X}"


def _ass_style_line(style: dict | None) -> str:
    if style is None:
        return ("Style: Reels,Arial,75,&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,"
                "-1,0,0,0,100,100,0,0,1,4,2,2,60,60,450,1")
    primary = _ass_bgr(style["primary_rgb"])
    outline = _ass_bgr(style["outline_rgb"])
    return (f"Style: Reels,{style['font']},{style['size1080']},&H00{primary},&H00{primary},&H00{outline},"
            f"&H80000000,{-int(style['bold'])},{-int(style['italic'])},0,0,{style['scale_x']},100,0,0,1,"
            f"{style['outline1080']:.2f},{style['shadow1080']:.2f},5,60,60,450,1")


def _ass_event_prefix(size: int, base_size: int, style: dict | None) -> str:
    prefix = r"{\blur0.6"
    if size != base_size:
        prefix += f"\\fs{size}"
    if style is not None:
        center = style["center1080"]
        y = min(1450, max(420, round(center[1]))) if center is not None else 1410
        prefix += f"\\pos(540,{y})"
    return prefix + "}"


def _ass_glyph_units(text):
    """Conservative Arial Bold width estimate, in font-size units."""
    import unicodedata

    total = 0.0
    for character in unicodedata.normalize("NFD", text):
        if unicodedata.combining(character) or character in "\u200d\ufe0e\ufe0f":
            continue
        if character.isspace():
            width = 0.30
        elif unicodedata.east_asian_width(character) in {"W", "F"}:
            width = 1.02
        elif character in "ilI|!.,:;'`":
            width = 0.31
        elif character in "fjrt()[]{}":
            width = 0.42
        elif character in "mwMW@%&":
            width = 0.94
        elif character.isupper():
            width = 0.71
        elif character.isdigit():
            width = 0.59
        elif character in "-/":
            width = 0.41
        else:
            width = 0.58
        total += width
    return total * 1.08


def _ass_clusters(text):
    """Keep Portuguese combining accents attached when wrapping a long word."""
    import unicodedata

    clusters = []
    for character in text:
        if clusters and (unicodedata.combining(character)
                         or character in "\u200d\ufe0e\ufe0f"
                         or clusters[-1].endswith("\u200d")):
            clusters[-1] += character
        else:
            clusters.append(character)
    return clusters


def _ass_wrap_word(text, font_size, available=928.0):
    """Visual line breaks never add/remove letters or split combining marks."""
    rows, row = [], ""
    for cluster in _ass_clusters(text):
        if row and _ass_glyph_units(row + cluster) * font_size > available:
            rows.append(row)
            row = ""
        row += cluster
    if row:
        rows.append(row)
    return rows or [text]


def _ass_group_layout(group, base_size=75, scale_x=100):
    """Keep ordinary captions at 75; resize/wrap only exceptional long words."""
    import math

    text = [ass_text(word.text) for word in group]
    available = 928 * 100 / scale_x
    width = _ass_glyph_units(" ".join(text)) * base_size
    if width <= available:
        return base_size, text
    # Greedy grouping already prevents wide multi-word lines. A single long
    # Portuguese word can still require a moderate font reduction or two rows.
    font_size = min(base_size, max(1, math.floor(base_size * available / max(1, width))))
    if font_size >= min(base_size, 56):
        return font_size, text
    font_size = min(base_size, 65)
    rows = _ass_wrap_word(text[0], font_size, available)
    # Pathological unbroken transcriptions still stay inside the frame.
    while len(rows) * font_size * 1.18 > 1250 and font_size > 24:
        font_size -= 2
        rows = _ass_wrap_word(text[0], font_size, available)
    return font_size, [r"\N".join(rows)]


def _ass_groups(tokens, base_size=75, scale_x=100):
    """At most three words; don't cram a wide phrase into a small font."""
    group = []
    for word in tokens:
        candidate = group + [word]
        width = _ass_glyph_units(" ".join(ass_text(item.text) for item in candidate)) * base_size * scale_x / 100
        if group and (len(candidate) > 3 or width > 928):
            yield group
            group = []
        group.append(word)
    if group:
        yield group


def _ass_tokens(clip, words):
    tokens = []
    # source_end is a manual boundary; don't caption the frozen/padded tail.
    spoken_limit = min(clip.duration, max(0.0, clip.end - clip.start))
    for index in clip.words:
        word = words[index]
        pieces = word.text.split()
        start = max(0.0, word.start - clip.start)
        end = min(spoken_limit, word.end - clip.start)
        if end <= start:
            continue
        for number, piece in enumerate(pieces):
            tokens.append(Word(start + (end - start) * number / len(pieces),
                               start + (end - start) * (number + 1) / len(pieces), piece))
    return tokens


def _ass_event_range(start, end, clip_start, clip_end):
    """ASS centiseconds, with a visible minimum and no events past the clip."""
    lower, upper = centiseconds(clip_start), centiseconds(clip_end)
    first = min(max(lower, centiseconds(start)), max(lower, upper - 1))
    last = min(upper, max(first + 1, centiseconds(end)))
    return first, last


def _ass_highlight_slices(group, offset, first, last):
    boundaries = {first, last}
    for word in group:
        boundaries.add(min(last, max(first, centiseconds(offset + word.start))))
        boundaries.add(min(last, max(first, centiseconds(offset + word.end))))
    ordered = sorted(boundaries)
    slices = []
    for start, end in zip(ordered, ordered[1:]):
        if end <= start:
            continue
        middle = (start + end) / 200
        spoken = [index for index, word in enumerate(group)
                  if offset + word.start <= middle < offset + word.end]
        active = max(spoken, key=lambda index: (group[index].start, index)) if spoken else None
        if slices and slices[-1][1] == start and slices[-1][2] == active:
            slices[-1] = (slices[-1][0], end, active)
        else:
            slices.append((start, end, active))
    return slices


def _append_ass_highlight(lines: list[str], clips: list[Clip], words: list[Word], style: dict | None = None) -> None:
    base_size, scale_x = (style["size1080"], style["scale_x"]) if style is not None else (75, 100)
    primary = _ass_bgr(style["primary_rgb"]) if style is not None else "FFFFFF"
    normal_color = f"{{\\1c&H{primary}&}}"
    offset_frames = 0
    for clip in clips:
        offset = offset_frames / FPS
        groups = list(_ass_groups(_ass_tokens(clip, words), base_size, scale_x))
        for index, group in enumerate(groups):
            start = offset + group[0].start
            end = offset + max(word.end for word in group)
            if index + 1 < len(groups):
                end = min(end, offset + groups[index + 1][0].start)
            first, last = _ass_event_range(start, end, offset, offset + clip.duration)
            if last <= first:
                continue
            size, rendered = _ass_group_layout(group, base_size, scale_x)
            prefix = _ass_event_prefix(size, base_size, style)
            events = _ass_highlight_slices(group, offset, first, last)
            for event_start, event_end, active in events:
                # Warm yellow on the current word. Every event contains the
                # complete readable block in the selected style.
                text = " ".join(
                    (r"{\1c&H5AD9FF&}" if number == active else normal_color) + piece
                    for number, piece in enumerate(rendered)
                )
                lines.append(
                    f"Dialogue: 0,{ass_time(event_start / 100)},{ass_time(event_end / 100)},Reels,,0,0,0,,"
                    + prefix + text
                )
        offset_frames += clip.frames


def write_ass(path: Path, clips: list[Clip], words: list[Word], *, highlight: bool = False,
              style: dict | None = None) -> None:
    if style is not None:
        style = checked_caption_style(style)
    lines = [
        "[Script Info]", "ScriptType: v4.00+", "PlayResX: 1080", "PlayResY: 1920",
        "WrapStyle: 2", "ScaledBorderAndShadow: yes", "", "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        _ass_style_line(style),
        "", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    if highlight:
        _append_ass_highlight(lines, clips, words, style)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8-sig")
        return
    offset_frames = 0
    for clip in clips:
        offset = offset_frames / FPS
        # Whisper normalmente fornece uma palavra por item. split garante <=3
        # palavras por bloco mesmo se um token transcrito contiver varios termos.
        tokens: list[Word] = []
        for index in clip.words:
            w = words[index]
            pieces = w.text.split()
            start = max(0.0, w.start - clip.start)
            end = min(clip.duration, w.end - clip.start)
            if end <= start:
                continue
            for j, piece in enumerate(pieces):
                tokens.append(Word(start + (end - start) * j / len(pieces),
                                   start + (end - start) * (j + 1) / len(pieces), piece))
        if style is None:
            groups = [tokens[index:index + 3] for index in range(0, len(tokens), 3)]
        else:
            base_size, scale_x = style["size1080"], style["scale_x"]
            groups = list(_ass_groups(tokens, base_size, scale_x))
        for index, group in enumerate(groups):
            start, end = offset + group[0].start, offset + max(w.end for w in group)
            if index + 1 < len(groups):
                end = min(end, offset + groups[index + 1][0].start)
            if centiseconds(end) <= centiseconds(start):
                continue
            if style is None:
                text = r"{\blur0.6}" + " ".join(ass_text(w.text) for w in group)
            else:
                size, rendered = _ass_group_layout(group, base_size, scale_x)
                text = _ass_event_prefix(size, base_size, style) + " ".join(rendered)
            # Blur apenas na borda/sombra; a fonte continua legivel.
            lines.append(f"Dialogue: 0,{ass_time(start)},{ass_time(end)},Reels,,0,0,0,," + text)
        offset_frames += clip.frames
    path.write_text("\n".join(lines) + "\n", encoding="utf-8-sig")


def fit_geometry(width: int = WIDTH, height: int = HEIGHT) -> str:
    """Mantem o plano inteiro e compoe um fundo suavizado na area livre."""
    ratio = f"{width}/{height}"
    # Recorta o fundo antes de aumentar a resolucao. Isso limita a memoria
    # mesmo para originais muito largos e respeita a proporcao dos pixels.
    crop = (f"crop=w='min(iw,max(2,trunc(ih*({ratio})/sar/2)*2))':"
            f"h='min(ih,max(2,trunc(iw*sar/({ratio})/2)*2))':"
            "x=(iw-ow)/2:y=(ih-oh)/2")
    foreground = (f"scale=w='if(gte(dar,{ratio}),{width},max(2,trunc({height}*dar/2)*2))':"
                  f"h='if(gte(dar,{ratio}),max(2,trunc({width}/dar/2)*2),{height})',setsar=1")
    return ("split=2[bgsrc][fgsrc];"
            f"[bgsrc]{crop},scale=270:480,setsar=1,gblur=sigma=12:steps=2,"
            f"scale={width}:{height},setsar=1[bg];"
            f"[fgsrc]{foreground}[fg];"
            "[bg][fg]overlay=x=(W-w)/2:y=(H-h)/2:shortest=1,setsar=1")


CUBE_NAME = "filtro.cube"


def cube_filter(name: str = CUBE_NAME) -> str:
    """Filtro de cor em RGB, entre a conversão da cor e a legenda, que assim não é tingida."""
    return ("scale=in_color_matrix=bt709:in_range=tv:out_range=pc,format=gbrp,"
            f"lut3d={name},scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,"
            "setparams=range=limited:color_primaries=bt709:color_trc=bt709:colorspace=bt709")


def make_segments(encoder: str, source: Path, folder: Path,
                  clips: list[Clip], *, start_index: int = 0,
                  has_audio: bool = True, framing: str = "cover",
                  center: tuple[float, float] | None = None,
                  audio_source: Path | None = None, still_image: bool = False,
                  resolution: str = DEFAULT_RESOLUTION, cube: str | None = None) -> Path:
    width, height = export_dimensions(resolution)
    if audio_source is not None and not has_audio:
        raise ValueError("Um WAV de voz limpo exige uma pista de audio ativa.")
    sibling = Path(encoder).with_name("ffprobe.exe" if os.name == "nt" else "ffprobe")
    inspector = str(sibling) if sibling.is_file() else shutil.which("ffprobe")
    if not inspector:
        raise RuntimeError("FFprobe nao encontrado para identificar a cor do video de entrada.")
    source_video = stream(probe(inspector, source), "video")
    if still_image:
        if has_audio or audio_source is not None:
            raise ValueError("Fotos devem ser montadas com áudio silencioso.")
        source_video = {**source_video, "pix_fmt": "rgb24", "color_space": "gbr",
                        "color_transfer": "iec61966-2-1", "color_primaries": "bt709", "color_range": "pc"}
    conversion = color_conversion(encoder, source_video, source.name)
    if framing == "fit":
        geometry = f"{conversion},{fit_geometry(width, height)}"
    elif framing == "cover":
        x, y = "(iw-ow)/2", "(ih-oh)/2"
        if center is not None:
            x = f"'clip(iw*{center[0]:.6f}-ow/2,0,iw-ow)'"
            y = f"'clip(ih*{center[1]:.6f}-oh/2,0,ih-oh)'"
        geometry = ("scale=w='max(2,trunc(ih*dar/2)*2)':h=ih,setsar=1,"
                    f"scale={width}:{height}:force_original_aspect_ratio=increase:force_divisible_by=2,"
                    f"crop={width}:{height}:{x}:{y},setsar=1,{conversion}")
    else:
        raise ValueError("Enquadramento inválido.")
    if cube is not None:
        geometry = f"{geometry},{cube_filter(cube)}"
    listing = [] if start_index else ["ffconcat version 1.0"]
    for index, clip in enumerate(clips):
        LOG.info("Cortando trecho %d/%d: %.3fs -> %.3fs", index + 1, len(clips), clip.start, clip.end)
        samples = clip.frames * (SAMPLE_RATE // FPS)
        # Primeiro ajusta pixels nao quadrados; depois preenche 9:16 sem deformar.
        video_filter = (
            f"fps=fps={FPS}:start_time=0,{geometry},"
            f"tpad=stop_mode=clone:stop={clip.frames},trim=end_frame={clip.frames},"
            f"setpts=N/({FPS}*TB),format=yuv420p"
        )
        audio_filter = (
            f"aresample={SAMPLE_RATE}:async=1:first_pts=0,"
            f"apad=whole_len={samples},atrim=end_sample={samples},asetpts=N/SR/TB"
        )
        filename = f"trecho_{start_index + index:05d}.mkv"
        # Autorotate padrao do FFmpeg aplica a display matrix antes do scale/crop.
        read_duration = clip.end - clip.start if clip.source_end is not None else clip.duration + 1
        if still_image:
            inputs = ["-loop", "1", "-framerate", str(FPS), "-t", f"{read_duration:.9f}", "-i", str(source)]
        else:
            inputs = ["-ss", f"{clip.start:.9f}", "-t", f"{read_duration:.9f}", "-i", str(source)]
        if audio_source is not None:
            # O WAV limpo conserva a origem da parte. O seek e aplicado
            # explicitamente tambem a ele, sem deslocar a voz nos jump cuts.
            inputs += ["-ss", f"{clip.start:.9f}", "-t", f"{read_duration:.9f}", "-i", str(audio_source)]
        elif not has_audio:
            inputs += ["-f", "lavfi", "-i", f"anullsrc=r={SAMPLE_RATE}:cl=stereo"]
        audio_map = "1:a:0" if audio_source is not None or not has_audio else "0:a:0"
        ffmpeg(encoder, [
            *inputs, "-map", "0:V:0", "-map", audio_map, "-sn", "-dn",
            "-vf", video_filter, "-af", audio_filter,
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "0", "-bf", "0",
            "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
            "-color_range", "tv", "-chroma_sample_location", "left",
            "-threads", "4", "-c:a", "pcm_s16le", "-ar", str(SAMPLE_RATE), "-ac", "2",
            "-map_metadata", "-1", "-metadata:s:v:0", "rotate=0", filename,
        ], cwd=folder)
        listing.extend([f"file '{filename}'", f"duration {clip.duration:.9f}"])
    path = folder / "montagem.ffconcat"
    with path.open("a" if start_index else "w", encoding="ascii", newline="\n") as manifest:
        manifest.write("\n".join(listing) + "\n")
    return path


# Transições escolhidas pela pessoa. "auto" é o comportamento de sempre (só amacia trocas muito bruscas).
TRANSITIONS = ("auto", "seca", "suave", "escurecer", "clarear", "deslizar", "zoom")
TRANSITION_FRAMES = 12  # 0,4 s na cena que entra
DIP_FRAMES = 9  # escurecer e clarear: 0,3 s de cada lado


def add_transitions(encoder: str, folder: Path, clips: list[Clip], boundaries: list[int], kind: str,
                    width: int, height: int) -> None:
    """Refaz só os trechos vizinhos de cada troca. O número de quadros e o som não mudam:
    nenhuma palavra, legenda, música ou batida sai do lugar."""
    if kind in {"auto", "seca"} or not boundaries:
        return
    dip = {"escurecer": "black", "clarear": "white"}.get(kind)
    wanted = DIP_FRAMES if dip else TRANSITION_FRAMES
    length = lambda index: min(wanted, clips[index].frames // 2)
    heads = {index: length(index) for index in boundaries}
    tails = {index - 1: length(index - 1) for index in boundaries} if dip else {}
    LOG.info("Fazendo a transição entre as cenas (%d troca(s))...", len(boundaries))
    for index in sorted(set(heads) | set(tails)):
        frames = clips[index].frames
        head, tail = heads.get(index, 0), tails.get(index, 0)
        name, made = f"trecho_{index:05d}.mkv", f"troca_{index:05d}.mkv"
        inputs = ["-i", name]
        if dip:
            steps = []
            if head:
                steps.append(f"fade=t=in:s=0:n={head}:color={dip}")
            if tail:
                steps.append(f"fade=t=out:s={frames - tail}:n={tail}:color={dip}")
            graph = f"[0:v]{','.join(steps) or 'null'}"
        elif not head:
            continue
        elif kind == "zoom":
            graph = (f"[0:v]zoompan=z='if(lt(on,{head}),1+0.35*pow(1-on/{head},2),1)':x='iw/2-iw/zoom/2':"
                     f"y='ih/2-ih/zoom/2':d=1:s={width}x{height}:fps={FPS}")
        else:
            # o último quadro da cena anterior fica parado por baixo (ou ao lado) enquanto a nova entra
            before = max(0.0, (clips[index - 1].frames - 2.5) / FPS)
            inputs += ["-ss", f"{before:.9f}", "-i", f"trecho_{index - 1:05d}.mkv"]
            hold = (f"[1:v]reverse,trim=end_frame=1,setpts=0,tpad=stop_mode=clone:stop={frames},"
                    f"setpts=N/({FPS}*TB)")
            if kind == "suave":
                graph = (f"{hold},format=yuva420p,fade=t=out:s=0:n={head}:alpha=1[hold];"
                         f"[0:v][hold]overlay=format=yuv420:eof_action=pass:enable='lt(n,{head})'")
            else:  # deslizar: a cena nova empurra a anterior para o lado
                graph = (f"{hold}[hold];[0:v]setpts=N/({FPS}*TB)[new];[hold][new]hstack=shortest=1,"
                         f"crop={width}:{height}:x='{width}*(1-pow(1-min((n+1)/{head + 1},1),2))':y=0")
        ffmpeg(encoder, [
            *inputs, "-filter_complex", f"{graph},setpts=N/({FPS}*TB),format=yuv420p[v]",
            "-map", "[v]", "-map", "0:a:0", "-frames:v", str(frames),
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "0", "-bf", "0",
            "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
            "-color_range", "tv", "-chroma_sample_location", "left",
            "-threads", "4", "-c:a", "copy", "-map_metadata", "-1", made,
        ], cwd=folder)
        os.replace(folder / made, folder / name)


def soundtrack_level(soundtrack: Path | None, no_speech: bool,
                     music_volume: int | None) -> int:
    if music_volume is not None:
        if soundtrack is None:
            raise ValueError("--volume-musica requer uma trilha local.")
        if type(music_volume) is not int or not 1 <= music_volume <= 100:
            raise ValueError("O volume da musica deve ser um inteiro de 1 a 100%.")
        return music_volume
    return 100 if no_speech else 18


SMOOTH_FRAMES = 7  # dissolução de 0,2 s nas trocas bruscas


def harsh_part_cuts(encoder: str, folder: Path, clips: list[Clip], boundaries: list[int]) -> list[int]:
    """Detect only sustained, strong jumps between separately uploaded parts.

    Each boundary is a segment index, not a source timestamp. Read at most
    three small frames on either side from the already normalized lossless
    segments. Failure or budget exhaustion leaves the cut unchanged.
    """
    if not boundaries or "tmix" not in filter_names(encoder):
        return []
    deadline = time.monotonic() + 15.0
    frame_bytes = 64 * 96 * 3
    offsets, total = {}, 0
    for index, clip in enumerate(clips):
        offsets[index] = total
        total += clip.frames
    cached = {}

    def sample(index: int, tail: bool):
        key = index, tail
        if key in cached:
            return cached[key]
        remaining = deadline - time.monotonic()
        if remaining <= 0.1 or clips[index].frames < 3:
            raise TimeoutError("Amostragem de emendas encerrada.")
        source = folder / f"trecho_{index:05d}.mkv"
        # Matroska rounds presentation timestamps to milliseconds. Seek half a
        # frame early so the intended third-from-last frame is never skipped.
        start = max(0.0, (clips[index].frames - 3.5) / FPS) if tail else 0.0
        completed = subprocess.run([
            encoder, "-hide_banner", "-v", "error", "-nostdin", "-threads", "2",
            "-ss", f"{start:.9f}", "-protocol_whitelist", "file,pipe", "-i", str(source),
            "-map", "0:V:0", "-an", "-sn", "-dn", "-filter_threads", "1",
            "-vf", "scale=64:96:flags=area,format=rgb24", "-frames:v", "3",
            "-f", "rawvideo", "pipe:1",
        ], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=min(5.0, remaining), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if completed.returncode or len(completed.stdout) != frame_bytes * 3:
            raise ValueError("Amostra de emenda incompleta.")
        cached[key] = [completed.stdout[n * frame_bytes:(n + 1) * frame_bytes] for n in range(3)]
        return cached[key]

    def difference(left: bytes, right: bytes) -> float:
        return sum(abs(a - b) for a, b in zip(left, right)) / (frame_bytes * 255)

    selected = []
    for boundary in boundaries[:12]:
        if time.monotonic() >= deadline:
            break
        try:
            before, after = sample(boundary - 1, True), sample(boundary, False)
            motion = max(difference(before[0], before[1]), difference(before[1], before[2]),
                         difference(after[0], after[1]), difference(after[1], after[2]))
            sustained = min(difference(before[-1], frame) for frame in after)
            if motion <= 0.10 and sustained >= max(0.22, 4 * motion):
                selected.append(offsets[boundary])
        except (OSError, ValueError, subprocess.SubprocessError, TimeoutError):
            LOG.debug("Emenda sem amostra confiável; preservando corte original.")
    if selected:
        LOG.info("Suavizando %d troca(s) brusca(s) entre partes; tempos e áudio preservados.", len(selected))
    return selected


def render(encoder: str, folder: Path, clips: list[Clip], destination: Path, *,
           no_speech: bool = False, soundtrack: Path | None = None,
           normalize_audio: bool = False, music_volume: int | None = None,
           framing: str = "cover", reference_accents: list[int] | None = None,
           part_boundaries: list[int] | None = None,
           resolution: str = DEFAULT_RESOLUTION) -> None:
    width, height = export_dimensions(resolution)
    scale = width // WIDTH
    percent = soundtrack_level(soundtrack, no_speech, music_volume)
    if normalize_audio and no_speech:
        raise ValueError("O nivelamento de voz so pode ser usado no modo com fala.")
    frames = sum(clip.frames for clip in clips)
    samples = frames * (SAMPLE_RATE // FPS)
    if reference_accents is not None:
        if (not isinstance(reference_accents, list) or len(reference_accents) > 96
                or any(type(frame) is not int or not 0 < frame < frames for frame in reference_accents)
                or reference_accents != sorted(set(reference_accents))):
            raise ValueError("Os tempos visuais da referência são inválidos.")
        change_expression = "mod(" + "+".join(f"gte(n,{frame})" for frame in reference_accents) + ",2)"
    # ass recebe um basename controlado com cwd=folder: nenhum D: ou apostrofo
    # chega ao parser de filtros. Equivale a escapar D\:/Reels/Temp/... corretamente.
    # Dimensoes fixas nos dois ramos evitam bugs de reconfiguracao do crop
    # presentes em builds FFmpeg que nao suportam mudar a escala a cada frame.
    if part_boundaries is not None and (not isinstance(part_boundaries, list)
            or any(type(index) is not int or not 0 < index < len(clips) for index in part_boundaries)
            or part_boundaries != sorted(set(part_boundaries))):
        raise ValueError("Os limites entre as partes são inválidos.")
    smoothed = harsh_part_cuts(encoder, folder, clips, part_boundaries or [])
    smoothing = ""
    if smoothed:
        enabled = "+".join(f"between(n,{frame},{frame + SMOOTH_FRAMES - 2})" for frame in smoothed)
        # Average of the last frames: right after the cut most are still from
        # the old take, then the new one takes over evenly (a short dissolve).
        # No frame is added or removed. Apply before ASS so lettering remains sharp.
        # tmix runs all the time (it needs the previous frames); the overlay
        # shows its result only around the cuts.
        smoothing = (f"split[nitido][base];[base]tmix=frames={SMOOTH_FRAMES}:weights='{' '.join('1' * SMOOTH_FRAMES)}'"
                     f"[suave];[nitido][suave]overlay=format=yuv420:enable='{enabled}',"
                     f"settb=1/{FPS},setpts=N,")
    caption_filter = smoothing + ("" if no_speech else "ass=filename=legendas.ass,")
    if no_speech and reference_accents is None:
        filters = (f"[0:v:0]fps=fps={FPS}:start_time=0,setpts=N/({FPS}*TB),"
                   f"setsar=1,{caption_filter}format=yuv420p[v]")
    elif reference_accents == [] or (reference_accents is None and framing in {"fit", "subject"}):
        filters = (f"[0:v:0]fps=fps={FPS}:start_time=0,setpts=N/({FPS}*TB),"
                   f"setsar=1,{caption_filter}format=yuv420p[v]")
    elif reference_accents is not None and framing in {"fit", "subject"}:
        # O plano inteiro continua visivel: o acento afasta o quadro em 6%,
        # sobre fundo suavizado, em vez de cortar suas bordas com zoom-in.
        filters = (
            f"[0:v:0]fps=fps={FPS}:start_time=0,setpts=N/({FPS}*TB),split=3[normal][bgsrc][small_src];"
            f"[bgsrc]scale=270:480,gblur=sigma=12:steps=2,scale={width}:{height}[back];"
            f"[small_src]scale={1012 * scale}:{1800 * scale}[small];"
            "[back][small]overlay=x=(W-w)/2:y=(H-h)/2:shortest=1[accent];"
            f"[normal][accent]overlay=x=0:y=0:enable='{change_expression}':shortest=1,"
            f"setsar=1,{caption_filter}format=yuv420p[v]"
        )
    else:
        filters = (
            f"[0:v:0]fps=fps={FPS}:start_time=0,setpts=N/({FPS}*TB),split=2[normal][zoom_src];"
            f"[zoom_src]scale={1242 * scale}:{2208 * scale},crop={width}:{height}:(iw-ow)/2:(ih-oh)/2[zoom];"
            "[normal][zoom]overlay=x=0:y=0:enable='"
            + (change_expression if reference_accents is not None else "mod(floor(t/5),2)")
            + "':shortest=1,"
            f"setsar=1,{caption_filter}format=yuv420p[v]"
        )
    inputs = ["-f", "concat", "-safe", "1", "-i", "montagem.ffconcat"]
    if soundtrack is not None:
        inputs += ["-stream_loop", "-1", "-i", str(soundtrack)]
    audio_filter = f"aresample={SAMPLE_RATE}:async=1:first_pts=0,"
    if normalize_audio:
        # Ganho limitado a 3x evita amplificacao excessiva do ruido. No mix,
        # threshold zero impede que pausas zerem pesos da suavizacao e acabem
        # atenuando a propria voz; sem trilha preservamos o ajuste legado.
        threshold = "0" if soundtrack is not None else "0.01"
        audio_filter += (f"dynaudnorm=f=250:g=15:p=0.85:m=3:r=0.10:t={threshold}:n=1:c=1,"
                         "alimiter=limit=0.85:level=0:latency=1,")
    audio_filter += f"apad=whole_len={samples},atrim=end_sample={samples},asetpts=N/SR/TB"
    audio_options = ["-map", "0:a:0", "-af", audio_filter]
    if soundtrack is not None:
        duration = frames / FPS
        fade = min(0.35, duration / 4)
        fade_start = duration - fade
        finish_audio = (f"alimiter=limit=0.90:level=0:latency=1,aresample={SAMPLE_RATE},"
                        f"apad=whole_len={samples},atrim=end_sample={samples},asetpts=N/SR/TB")
        # Loop vem antes do trim/fades: a trilha nao termina antes do video nem
        # repete o fade em cada volta. A voz nunca passa pelos fades da musica.
        filters += (
            f";[1:a:0]aresample={SAMPLE_RATE}:async=1:first_pts=0,"
            f"aformat=sample_fmts=fltp:sample_rates={SAMPLE_RATE}:channel_layouts=stereo,"
            f"apad=whole_len={samples},atrim=end_sample={samples},asetpts=N/SR/TB,"
            f"volume={percent / 100:.4f},afade=t=in:st=0:d={fade:.9f},"
            f"afade=t=out:st={fade_start:.9f}:d={fade:.9f}[musica]"
        )
        if no_speech:
            filters += f";[musica]{finish_audio}[a]"
        else:
            # O detector recebe apenas a voz, ja nivelada se solicitado, com
            # o mesmo relogio do mix. Nao ha realimentacao da propria musica.
            filters += (
                f";[0:a:0]{audio_filter},"
                f"aformat=sample_fmts=fltp:sample_rates={SAMPLE_RATE}:channel_layouts=stereo,"
                "asplit=2[voz][detector];"
                "[musica][detector]sidechaincompress=threshold=0.015:ratio=8:attack=15:"
                "release=220:knee=4:link=maximum:detection=rms:makeup=1[musica_baixa];"
                "[voz][musica_baixa]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,"
                f"{finish_audio}[a]"
            )
        audio_options = ["-map", "[a]"]
    encode_arguments = [
        *inputs, "-filter_complex", filters, "-map", "[v]", *audio_options,
        "-t", f"{frames / FPS:.9f}", "-c:v", "libx264", "-crf", "20", "-preset", "fast",
        "-threads", "4", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
        "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
        "-color_range", "tv", "-chroma_sample_location", "left",
        "-ar", str(SAMPLE_RATE), "-ac", "2", "-movflags", "+faststart",
        "-map_metadata", "-1", "-metadata:s:v:0", "rotate=0", str(destination),
    ]
    if os.environ.get("REELS_STUDIO_PROGRESS") == "1":
        _progress_record(["duration", frames / FPS])
        ffmpeg_render_progress(encoder, encode_arguments, frames, cwd=folder)
    else:
        ffmpeg(encoder, encode_arguments, cwd=folder)


def validate_output(inspector: str, encoder: str, path: Path, frames: int, *,
                    resolution: str = DEFAULT_RESOLUTION) -> None:
    width, height = export_dimensions(resolution)
    if not path.is_file() or path.stat().st_size < 1024:
        raise RuntimeError("Arquivo final ausente ou vazio.")
    info = probe(inspector, path)
    video, audio = stream(info, "video"), stream(info, "audio")
    if (video.get("width"), video.get("height"), video.get("codec_name"), audio.get("codec_name")) != (
            width, height, "h264", "aac"):
        raise RuntimeError("A saida nao possui os codecs/resolucao esperados.")
    if Fraction(video.get("avg_frame_rate", "0/1")) != FPS:
        raise RuntimeError("A saida nao esta a 30 fps.")
    actual_frames = int(video.get("nb_frames", 0))
    if actual_frames != frames:
        raise RuntimeError(f"Numero de quadros inesperado: {actual_frames}; esperado: {frames}.")
    expected = frames / FPS
    for kind, item in (("video", video), ("audio", audio)):
        actual = float(item.get("duration", 0))
        if abs(actual - expected) > 0.10:
            raise RuntimeError(f"Duracao do {kind} inesperada: {actual:.3f}s; esperado: {expected:.3f}s.")
        if abs(float(item.get("start_time", 0))) > 0.05:
            raise RuntimeError(f"Inicio do {kind} nao esta proximo de zero.")
    # Decodificacao integral detecta arquivo truncado antes de arquivar o bruto.
    ffmpeg(encoder, ["-xerror", "-i", str(path), "-map", "0:v:0", "-map", "0:a:0", "-f", "null", "-"])


def archive(source: Path, folder: Path) -> Path:
    target = folder / source.name
    if target.exists():
        name, extension = (source.name, "") if source.is_dir() else (source.stem, source.suffix)
        target = folder / f"{name}_{time.strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:8]}{extension}"
    # Pastas do mesmo disco: rename e atomico e no Windows nao sobrescreve destino.
    source.rename(target)
    return target


class Listener:
    """Reconhecedor de fala que sai da memória (mais de 1 GB) enquanto o vídeo é montado."""

    def __init__(self, load, device: str):
        self.load, self.device = load, device
        self.model = load()

    def transcribe(self, *args, **options):
        if self.model is None:
            self.model = self.load()
        return self.model.transcribe(*args, **options)

    def release(self) -> None:
        self.model = None
        gc.collect()


def lower_priority() -> None:
    """Deixa o computador livre para a pessoa: este processo e os que ele abre cedem a vez."""
    if os.name == "nt":
        import ctypes
        kernel = ctypes.WinDLL("kernel32")
        kernel.GetCurrentProcess.restype = ctypes.c_void_p
        light = os.environ.get("REELS_LEVE") == "1"  # "usar menos o computador" nas Configurações
        kernel.SetPriorityClass(ctypes.c_void_p(kernel.GetCurrentProcess()),
                                subprocess.IDLE_PRIORITY_CLASS if light else subprocess.BELOW_NORMAL_PRIORITY_CLASS)
        if light:  # metade dos núcleos, herdada pelo FFmpeg; o número de threads (e o arquivo) não muda
            mine, whole = ctypes.c_size_t(), ctypes.c_size_t()
            process = ctypes.c_void_p(kernel.GetCurrentProcess())
            if kernel.GetProcessAffinityMask(process, ctypes.byref(mine), ctypes.byref(whole)):
                cores = [bit for bit in range(64) if mine.value >> bit & 1]
                chosen = sum(1 << bit for bit in cores[:max(1, len(cores) // 2)])
                kernel.SetProcessAffinityMask(process, ctypes.c_size_t(chosen))


def prepare_part(source: Path, model, encoder: str, inspector: str,
                 wav: Path, *, trim: tuple[float, float] | None = None,
                 audio_source: Path | None = None,
                 max_pause: float | None = None) -> tuple[list[Word], list[Clip]]:
    info = probe(inspector, source)
    stream(info, "video")
    stream(info, "audio")
    duration = media_duration(info)
    LOG.info("Transcrevendo... %s", source.name)
    # first_pts=0 preserva um eventual atraso inicial de audio inserindo silencio.
    ffmpeg(encoder, ["-i", str(audio_source or source), "-map", "0:a:0", "-vn",
                     "-af", "aresample=16000:async=1:first_pts=0", "-ac", "1",
                     "-c:a", "pcm_s16le", str(wav)])
    with wave.open(str(wav), "rb") as audio:
        duration = min(duration, audio.getnframes() / audio.getframerate())
    result = model.transcribe(
        str(wav), language="pt", task="transcribe", word_timestamps=True,
        fp16=str(model.device).startswith("cuda"), verbose=False,
        condition_on_previous_text=False, hallucination_silence_threshold=1.0,
    )
    words = read_words(result, duration)
    pause_options = {"max_pause": max_pause} if max_pause is not None else {}
    if trim is not None:
        start, end = trim
        # Exclui palavras parciais e impede que o respiro recupere o audio de
        # uma palavra excluida que atravessava uma das bordas manuais.
        lower = max([start, *(word.end for word in words if word.start < start)])
        upper = min([end, *(word.start for word in words if word.end > end)])
        words = [word for word in words if lower <= word.start and word.end <= upper]
        if not words:
            raise ValueError(f"O corte manual de {source.name} nao contem palavras completas.")
        LOG.info("Aplicando corte manual de %.3fs a %.3fs antes de remover pausas...", start, end)
        return words, build_clips(words, duration, bounds=(lower, upper), **pause_options)
    LOG.info("Detectando pausas maiores que %.2fs... %d palavras",
             MAX_PAUSE if max_pause is None else max_pause, len(words))
    return words, build_clips(words, duration, **pause_options)


def denoise_part(source: Path, destination: Path, encoder: str, inspector: str) -> Path:
    from reels_denoise import clean_audio
    return clean_audio(ROOT, source, destination, encoder, inspector, report=LOG.info)


def plugin_command(name: str) -> list[str]:
    python = ROOT / "Ferramentas" / "plugins" / name / "Scripts" / "python.exe"
    script = Path(__file__).with_name(f"reels_{name}.py")
    if not python.is_file() or not script.is_file():
        raise FileNotFoundError(f"A ferramenta local de {name} precisa ser instalada no Reels Studio.")
    return [str(python), "-B", str(script)]


def part_framing(encoder: str, source: Path, clips: list[Clip]) -> dict:
    model = ROOT / "Modelos" / "blaze_face_short_range.tflite"
    if not model.is_file():
        raise FileNotFoundError("Modelo local de enquadramento ausente. Reinstale a ferramenta de enquadramento.")
    first, last = clips[0].start, clips[-1].end
    LOG.info("Analisando enquadramento da pessoa em %s...", source.name)
    command = [*plugin_command("subject"), encoder, str(source), str(model),
               f"{first:.9f}", f"{last - first:.9f}"]
    result = json.loads(run(command, timeout=65))
    if result is None:
        LOG.info("Sem rosto principal bem definido em %s. Mostrando a cena inteira.", source.name)
        return {"framing": "fit"}
    center = tuple(result.get(axis) for axis in ("x", "y")) if isinstance(result, dict) else ()
    if len(center) != 2 or not all(number(value) and 0 <= value <= 1 for value in center):
        raise ValueError("A ferramenta de enquadramento retornou uma posição inválida.")
    return {"center": center}


def visual_clip(info: dict, trim: tuple[float, float] | None) -> Clip:
    start, end = trim if trim is not None else (0.0, video_duration(info))
    frames = max(1, math.ceil((end - start) * FPS - 1e-8))
    return Clip(start, frames, (), end if trim is not None else None)


def photo_duration(profile: dict | None, part_index: int) -> float:
    seconds = profile["scene_seconds"] if profile is not None else []
    return seconds[part_index % len(seconds)] if seconds else PHOTO_SECONDS


def photo_clip(profile: dict | None, part_index: int, trim: tuple[float, float] | None) -> Clip:
    start, end = trim if trim is not None else (0.0, photo_duration(profile, part_index))
    if not number(start) or not number(end) or not 0 <= start < end <= 120:
        raise ValueError("A duração escolhida para a foto deve estar entre 0 e 120 segundos.")
    return Clip(start, max(1, math.ceil((end - start) * FPS - 1e-8)), (), end)


def photo_reference_plan(count: int, profile: dict | None) -> tuple[list[Clip], list[int]] | None:
    """Agrupa planos consecutivos por foto; o render muda a vista nos cortes.

    reference_seconds identifica analise de VIDEO. Perfis legados e referencias
    de foto nao ganham duracao/cortes que nao foram medidos.
    """
    if profile is None or "reference_seconds" not in profile:
        return None
    frames = max(1, round(profile["reference_seconds"] * FPS))
    if not 0 < count <= frames:
        return None
    boundaries, elapsed = [0], 0.0
    for duration in profile["scene_seconds"]:
        elapsed += duration
        boundary = round(elapsed * FPS)
        if boundary >= frames:
            break
        if boundary > boundaries[-1] and frames - boundary >= round(0.2 * FPS):
            boundaries.append(boundary)
    boundaries.append(frames)
    shots = len(boundaries) - 1
    if shots < count:
        # Ha mais fotos que planos observados. Cada foto continua aparecendo,
        # sem repetir fotos ou apresentar crops como novas cenas da referencia.
        boundaries = [round(index * frames / count) for index in range(count + 1)]
        return ([Clip(0, stop - start, (), (stop - start) / FPS)
                 for start, stop in zip(boundaries, boundaries[1:])], [])
    allocations = [0] * count
    for index, (start, stop) in enumerate(zip(boundaries, boundaries[1:])):
        allocations[index * count // shots] += stop - start
    clips = [Clip(0, length, (), length / FPS) for length in allocations]
    return clips, boundaries[1:-1]


def reference_visual_clip(clip: Clip, profile: dict, part_index: int) -> Clip:
    seconds = profile["scene_seconds"]
    if not seconds:
        return clip
    target = max(1, round(seconds[part_index % len(seconds)] * FPS))
    frames = min(clip.frames, target)
    if frames == clip.frames:
        return clip
    return replace(clip, frames=frames, source_end=min(clip.end, clip.start + frames / FPS))


def reference_visual_accents(clips: list[Clip], profile: dict) -> list[int]:
    """Um take unico/manual e preservado; muda apenas a vista, sem ASR."""
    seconds = profile["scene_seconds"]
    if not seconds:
        return []
    total = sum(clip.frames for clip in clips)
    accents, target = [], 0.0
    spacing = math.ceil(0.45 * FPS)
    for index in range(8192):
        target += seconds[index % len(seconds)] * FPS
        frame = round(target)
        if frame >= total - spacing or len(accents) >= 96:
            break
        if frame - (accents[-1] if accents else 0) >= spacing:
            accents.append(frame)
    return accents


def reference_accents(clips: list[Clip], words: list[Word], profile: dict) -> list[int]:
    """Trocas visuais, sem cortar audio, encaixadas entre palavras/trechos."""
    seconds = profile["scene_seconds"]
    if not seconds:
        return []
    total = sum(clip.frames for clip in clips)
    candidates, pauses = set(), set()
    offset = 0
    for clip in clips:
        spoken_end = -math.inf
        for before, after in zip(clip.words, clip.words[1:]):
            left, right = words[before], words[after]
            spoken_end = max(spoken_end, left.end)
            if right.start < spoken_end:
                continue
            frame = offset + round(((spoken_end + right.start) / 2 - clip.start) * FPS)
            if offset < frame < offset + clip.frames:
                candidates.add(frame)
                if right.start - spoken_end >= 0.06:
                    pauses.add(frame)
        offset += clip.frames
        if offset < total:
            candidates.add(offset)
            pauses.add(offset)
    candidates, pauses = sorted(candidates), sorted(pauses)
    accents, target = [], 0.0
    spacing = math.ceil(0.45 * FPS)
    for index in range(8192):
        duration = seconds[index % len(seconds)]
        target += duration * FPS
        if target >= total - spacing or len(accents) >= 96:
            break
        lower = (accents[-1] if accents else 0) + spacing
        tolerance = max(0.20, min(0.9, duration * 0.4)) * FPS
        selected = None
        for values in (pauses, candidates):
            where = bisect_right(values, target)
            near = [frame for frame in values[max(0, where - 1):where + 1]
                    if lower <= frame <= total - spacing and abs(frame - target) <= tolerance]
            if near:
                selected = min(near, key=lambda frame: (abs(frame - target), frame))
                break
        if selected is not None:
            accents.append(selected)
    return accents


def cuts_on_beats(clips: list[Clip], soundtrack: Path, *,
                  protected: frozenset[int] = frozenset()) -> list[Clip]:
    total = sum(clip.frames for clip in clips)
    LOG.info("Buscando as batidas da trilha para ajustar os cortes...")
    data = json.loads(run([*plugin_command("beat"), str(soundtrack), f"{total / FPS:.9f}"], timeout=180))
    if not isinstance(data, list) or not all(number(t) and 0 <= t <= total / FPS + 1 / FPS for t in data):
        raise ValueError("A ferramenta de batidas retornou tempos inválidos.")
    beats = sorted({round(t * FPS) for t in data})
    timeline = changes = 0
    aligned = []
    for index, clip in enumerate(clips[:-1]):
        boundary = timeline + clip.frames
        before = bisect_right(beats, boundary) - 1
        if before >= 0 and index not in protected:
            frames = beats[before] - timeline
            if frames >= math.ceil(0.45 * FPS) and 0 < clip.frames - frames <= round(0.27 * FPS):
                clip = replace(clip, frames=frames, source_end=min(clip.end, clip.start + frames / FPS))
                changes += 1
        aligned.append(clip)
        timeline += clip.frames
    aligned.append(clips[-1])
    LOG.info("%d corte(s) ajustado(s) à batida em %d transição(ões).", changes, len(clips) - 1)
    return aligned


def process_video(source: Path, model, encoder: str, inspector: str,
                  output: Path, processed: Path, temporary: Path, *,
                  no_speech: bool = False, soundtrack: Path | None = None,
                  cuts: dict[str, tuple[float, float]] | None = None,
                  normalize_audio: bool = False, music_volume: int | None = None,
                  framing: str | None = None, highlight: bool = False,
                  beat_sync: bool = False, reduce_noise: bool = False,
                  reference_profile: dict | None = None,
                  visual_parts: frozenset[str] | set[str] | None = None,
                  resolution: str = DEFAULT_RESOLUTION, caption_style: dict | None = None,
                  color_filter: str = "Original", filter_strength: int = 100,
                  transition: str = "auto") -> None:
    width, height = export_dimensions(resolution)
    if transition not in TRANSITIONS:
        raise ValueError("Transição inválida.")
    quality_options = {"resolution": resolution} if resolution != DEFAULT_RESOLUTION else {}
    if reference_profile is not None:
        reference_profile = checked_reference_profile(reference_profile)
    if caption_style is not None:
        caption_style = checked_caption_style(caption_style)
    if framing is None:
        framing = reference_profile["framing"] if reference_profile is not None else "cover"
    if framing not in {"cover", "fit", "subject"}:
        raise ValueError("Enquadramento inválido.")
    parts = source_parts(source)
    photos = {part: is_photo(part) for part in parts}
    if visual_parts is not None and (not isinstance(visual_parts, (set, frozenset))
                                    or any(not isinstance(name, str) for name in visual_parts)):
        raise ValueError("As partes visuais devem ser um conjunto de nomes de partes existentes.")
    marked = frozenset(name.casefold() for name in (visual_parts or ()))
    if not marked <= {part.name.casefold() for part in parts}:
        raise ValueError("Uma parte visual informada não existe nesta entrada.")
    if not no_speech and all(photos[part] or part.name.casefold() in marked for part in parts):
        no_speech = True
        normalize_audio = reduce_noise = highlight = False
        LOG.info("Entrada só com fotos/partes visuais: montando sem transcrição de voz.")
    soundtrack_level(soundtrack, no_speech, music_volume)
    if normalize_audio and no_speech:
        raise ValueError("O nivelamento de voz so pode ser usado no modo com fala.")
    if reduce_noise and no_speech:
        raise ValueError("Reduzir ruido so pode ser usado no modo com fala.")
    if no_speech and highlight:
        raise ValueError("A legenda dinamica so pode ser usada no modo com fala.")
    frame_options = {"framing": framing} if framing != "cover" else {}
    if beat_sync and (not no_speech or soundtrack is None or len(parts) < 2):
        raise ValueError("Cortar na batida exige o modo Sem fala, uma trilha local e pelo menos duas partes.")
    photo_plan = (photo_reference_plan(len(parts), reference_profile)
                  if all(photos.values()) and not cuts and not beat_sync else None)
    if photo_plan is not None:
        LOG.info("Montagem de fotos cobrindo a referência inteira: %.2fs; %d mudança(s) de plano.",
                 sum(clip.frames for clip in photo_plan[0]) / FPS, len(photo_plan[1]))
    if reference_profile is not None:
        LOG.info("Aplicando ritmo da referência: %d cenas; enquadramento %s.",
                 len(reference_profile["scene_seconds"]), framing)
        if beat_sync:
            LOG.info("Cortes na batida escolhidos pelo usuário prevalecem sobre as durações da referência.")
    destination = output / output_name(source)
    if destination.exists():
        raise FileExistsError(f"Saida ja existe: {destination}. Bruto preservado para evitar sobrescrita.")
    original_signatures = {part: signature(part) for part in parts}
    soundtrack_signature = signature(soundtrack) if soundtrack is not None else None
    partial = output / f".{uuid4().hex}.partial.mp4"
    try:
        with tempfile.TemporaryDirectory(prefix="reel_", dir=temporary) as work:
            folder = Path(work)
            segment_options = dict(quality_options)
            if color_filter != "Original" and filter_strength:
                LOG.info("Aplicando o filtro de cor %s...", color_filter)
                from reels_photo_edit import write_cube
                write_cube(color_filter, filter_strength, folder / CUBE_NAME)
                segment_options["cube"] = CUBE_NAME
            render_track = soundtrack
            if soundtrack is not None:
                LOG.info("Preparando audio da trilha local... %s", soundtrack.name)
                # Decodificar so o audio uma vez tambem remove priming de MP3/AAC
                # e faz o loop seguir a duracao da musica, nao a imagem do MOV/MP4.
                render_track = folder / "trilha.wav"
                ffmpeg(encoder, ["-i", str(soundtrack), "-map", "0:a:0", "-vn", "-sn", "-dn",
                                 "-af", f"aresample={SAMPLE_RATE},asetpts=N/SR/TB",
                                 "-c:a", "pcm_s16le", "-ar", str(SAMPLE_RATE), "-ac", "2", str(render_track)])
                with wave.open(str(render_track), "rb") as audio:
                    if not audio.getnframes():
                        raise ValueError("A trilha selecionada nao contem audio decodificavel.")
            timeline_words: list[Word] = []
            timeline_clips: list[Clip] = []
            part_boundaries: list[int] = []
            scene_starts: list[int] = []  # onde começa cada arquivo, também no corte pela batida
            visual_info = {part: probe(inspector, part) for part in parts if not photos[part]} if beat_sync else {}
            beat_clips = []
            if beat_sync:
                planned = [photo_clip(None, index, (cuts or {}).get(part.name.casefold())) if photos[part]
                           else visual_clip(visual_info[part], (cuts or {}).get(part.name.casefold()))
                           for index, part in enumerate(parts)]
                protected = frozenset(index for index, part in enumerate(parts) if part.name.casefold() in marked)
                beat_options = {"protected": protected} if protected else {}
                beat_clips = cuts_on_beats(planned, render_track, **beat_options)
            for index, part in enumerate(parts, start=1):
                if source.is_dir():
                    LOG.info("Parte %d/%d de %s: %s", index, len(parts), source.name, part.name)
                trim = cuts.get(part.name.casefold()) if cuts is not None else None
                if photos[part]:
                    LOG.info("Preparando foto %s...", part.name)
                    normalized = photo_tools()[1](part, folder / f"foto_{index:05d}.png")
                    words, clips = [], [beat_clips[index - 1] if beat_sync
                                       else photo_plan[0][index - 1] if photo_plan is not None
                                       else photo_clip(reference_profile, index - 1, trim)]
                    geometry = {"framing": "fit"} if framing == "subject" else frame_options
                    make_segments(encoder, normalized, folder, clips, start_index=len(timeline_clips),
                                  has_audio=False, still_image=True, **geometry, **segment_options)
                elif no_speech or part.name.casefold() in marked:
                    info = visual_info[part] if beat_sync else probe(inspector, part)
                    words, clips = [], [beat_clips[index - 1] if beat_sync else visual_clip(info, trim)]
                    if (reference_profile is not None and not beat_sync
                            and len(parts) > 1 and trim is None and part.name.casefold() not in marked):
                        clips = [reference_visual_clip(clips[0], reference_profile, index - 1)]
                    has_audio = any(item.get("codec_type") == "audio" for item in info.get("streams", []))
                    # Uma trilha substitui integralmente o audio dos takes.
                    # Nao e necessario decodifica-lo durante a normalizacao.
                    geometry = part_framing(encoder, part, clips) if framing == "subject" else frame_options
                    make_segments(encoder, part, folder, clips, start_index=len(timeline_clips),
                                  has_audio=has_audio and soundtrack is None and part.name.casefold() not in marked,
                                  **geometry, **segment_options)
                else:
                    transcription_options = {"trim": trim} if trim is not None else {}
                    if reference_profile is not None:
                        transcription_options["max_pause"] = reference_pause_limit(reference_profile)
                    cleaned = denoise_part(part, folder / "voz_limpa.wav", encoder, inspector) if reduce_noise else None
                    if cleaned is not None:
                        transcription_options["audio_source"] = cleaned
                    words, clips = prepare_part(part, model, encoder, inspector,
                                                folder / "audio.wav", **transcription_options)
                    geometry = part_framing(encoder, part, clips) if framing == "subject" else dict(frame_options)
                    if timeline_clips:
                        geometry["start_index"] = len(timeline_clips)
                    if cleaned is not None:
                        geometry["audio_source"] = cleaned
                    make_segments(encoder, part, folder, clips, **geometry, **segment_options)
                if timeline_clips and clips:
                    scene_starts.append(len(timeline_clips))
                if timeline_clips and clips and not beat_sync:
                    part_boundaries.append(len(timeline_clips))
                word_offset = len(timeline_words)
                timeline_clips.extend(replace(clip, words=tuple(i + word_offset for i in clip.words))
                                      for clip in clips)
                timeline_words.extend(words)
            if isinstance(model, Listener):
                model.release()
            if transition != "auto":
                add_transitions(encoder, folder, timeline_clips, scene_starts, transition, width, height)
                part_boundaries = []  # a escolha da pessoa substitui a suavização automática
            frames = sum(clip.frames for clip in timeline_clips)
            LOG.info("Montando %d trechos em %dx%d; duração final %.2fs", len(timeline_clips),
                     width, height, frames / FPS)
            if no_speech:
                LOG.info("Finalizando takes completos%s...", " com trilha local" if soundtrack else "")
                options = {"no_speech": True, "soundtrack": render_track, **frame_options}
                if photo_plan is not None:
                    options["reference_accents"] = photo_plan[1]
                    LOG.info("Aplicando mudanças de enquadramento nas fotos; não são movimentos da pessoa retratada.")
                elif reference_profile is not None and (len(parts) == 1 or cuts):
                    options["reference_accents"] = reference_visual_accents(timeline_clips, reference_profile)
                    LOG.info("Preservando duração escolhida e aplicando %d acento(s) visual(is) da referência.",
                             len(options["reference_accents"]))
                if music_volume is not None:
                    options["music_volume"] = music_volume
                if part_boundaries:
                    options["part_boundaries"] = part_boundaries
                render(encoder, folder, timeline_clips, partial, **options, **quality_options)
            else:
                caption_options = {"highlight": True} if highlight else {}
                if caption_style is not None:
                    LOG.info("Aplicando o estilo aproximado da legenda da referência.")
                    caption_options["style"] = caption_style
                if os.environ.get("REELS_STUDIO_REVIEW"):
                    from reels_caption_review import review
                    LOG.info("Aguardando a revisão do texto da legenda...")
                    timeline_words = review(Path(os.environ["REELS_STUDIO_REVIEW"]), timeline_clips, timeline_words, FPS,
                                            lambda count: _progress_record(["review", count]))
                write_ass(folder / "legendas.ass", timeline_clips, timeline_words, **caption_options)
                LOG.info("Aplicando legendas%s...", " e zoom" if framing == "cover" else "")
                options = dict(frame_options)
                if reference_profile is not None:
                    accents = reference_accents(timeline_clips, timeline_words, reference_profile)
                    options["reference_accents"] = accents
                    LOG.info("%d mudança(s) visual(is) no ritmo da referência, entre palavras/trechos.", len(accents))
                if normalize_audio:
                    LOG.info("Nivelando voz e limitando picos de audio...")
                    options["normalize_audio"] = True
                if soundtrack is not None:
                    LOG.info("Mixando trilha a %d%% com reducao automatica durante a voz...",
                             soundtrack_level(soundtrack, False, music_volume))
                    options["soundtrack"] = render_track
                if music_volume is not None:
                    options["music_volume"] = music_volume
                if part_boundaries:
                    options["part_boundaries"] = part_boundaries
                render(encoder, folder, timeline_clips, partial, **options, **quality_options)
            LOG.info("Validando arquivo final...")
            validate_output(inspector, encoder, partial, frames, **quality_options)
            if {part: signature(part) for part in source_parts(source)} != original_signatures:
                raise RuntimeError("A entrada mudou durante a edicao. Aguarde a copia terminar e tente novamente.")
            if soundtrack is not None and signature(soundtrack) != soundtrack_signature:
                raise RuntimeError("A trilha mudou durante a edicao. Aguarde a copia terminar e tente novamente.")
            if destination.exists():
                raise FileExistsError(f"Saida criada por outro processo: {destination}")
            partial.rename(destination)
            try:
                archived = archive(source, processed)
            except OSError as exc:
                raise RuntimeError(
                    f"Video final salvo em {destination}, mas nao foi possivel arquivar o bruto: {exc}. "
                    "Mova a entrada manualmente para Processados."
                ) from exc
            LOG.info("Concluído! %s | Original: %s", destination, archived)
    finally:
        with contextlib.suppress(OSError):
            partial.unlink(missing_ok=True)


@contextlib.contextmanager
def single_instance(path: Path):
    """Lock do SO: liberado inclusive se o processo for encerrado abruptamente."""
    with path.open("a+b") as handle:
        handle.seek(0, os.SEEK_END)
        if not handle.tell():
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        if os.name == "nt":
            import msvcrt
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise RuntimeError("Outra instancia de editar_reels.py ja esta rodando.") from exc
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)


def main() -> int:
    parser = argparse.ArgumentParser(description="Edita vídeos, fotos e pastas de partes da pasta Brutos.")
    parser.add_argument("--modelo", choices=("small", "base"), default="small")
    parser.add_argument("--dispositivo", choices=("auto", "cpu", "cuda"), default="auto")
    parser.add_argument("--arquivo-modelo", type=Path,
                        help="Caminho de um checkpoint Whisper .pt ja disponivel localmente.")
    parser.add_argument("--entrada", metavar="NOME",
                        help="Processa somente este vídeo, foto ou esta pasta diretamente em Brutos.")
    parser.add_argument("--resolucao", choices=tuple(EXPORT_RESOLUTIONS), default=DEFAULT_RESOLUTION,
                        help="Resolução vertical de saída: Full HD 1080x1920 ou 4K 2160x3840.")
    parser.add_argument("--sem-fala", action="store_true",
                        help="Une takes completos, sem transcricao, legendas ou zoom periodico.")
    parser.add_argument("--trilha", type=Path, metavar="ARQUIVO",
                        help="Musica local: fundo com reducao durante a voz; substitui o original com --sem-fala.")
    parser.add_argument("--volume-musica", type=int, metavar="PERCENTUAL",
                        help="Volume da trilha, de 1 a 100%%; padrao com fala 18%%, sem fala 100%%.")
    parser.add_argument("--enquadramento", choices=("preencher", "centro", "inteiro", "pessoa"), default=None,
                        help="Recorte central, imagem inteira ou rosto; escolha explicita prevalece sobre a referencia.")
    parser.add_argument("--perfil-referencia", type=Path, metavar="JSON",
                        help="JSON local com scene_seconds e framing; aplica ritmo e formato da referencia.")
    parser.add_argument("--sincronizar-batida", action="store_true",
                        help="Alinha cortes próximos das batidas no modo Sem fala com trilha local.")
    parser.add_argument("--legenda-dinamica", action="store_true",
                        help="Destaca a palavra falada nas legendas.")
    parser.add_argument("--estilo-legenda", type=Path, metavar="JSON",
                        help="JSON local com a estimativa visual da legenda de referência.")
    parser.add_argument("--cortes", type=Path, metavar="JSON",
                        help="JSON absoluto fora do grupo, com inicio/fim por nome de parte; requer --entrada.")
    parser.add_argument("--partes-visuais", type=Path, metavar="JSON",
                        help="JSON absoluto fora do grupo, lista de nomes de partes sem voz/audio; requer --entrada.")
    parser.add_argument("--nivelar-audio", action="store_true",
                        help="Nivela o volume da voz e limita picos; disponivel somente no modo com fala.")
    parser.add_argument("--reduzir-ruido", action="store_true",
                        help="Limpa a voz localmente antes da transcricao; somente no modo com fala.")
    parser.add_argument("--filtro", default="Original", metavar="NOME",
                        help="Filtro de cor nos vídeos e fotos; a legenda não muda.")
    parser.add_argument("--forca-filtro", type=int, default=100, metavar="PERCENTUAL",
                        help="Força do filtro, de 0 a 100%%.")
    parser.add_argument("--transicao", choices=TRANSITIONS, default="auto",
                        help="Troca entre um arquivo e outro; auto só amacia as muito bruscas.")
    args = parser.parse_args()
    if not 0 <= args.forca_filtro <= 100:
        parser.error("--forca-filtro deve ser um inteiro de 0 a 100.")
    if args.filtro != "Original":
        from reels_photo_edit import FILTERS  # carrega o NumPy, por isso só quando há filtro
        if args.filtro not in FILTERS:
            parser.error(f"--filtro deve ser um destes: {', '.join(FILTERS)}.")
    if args.volume_musica is not None and args.trilha is None:
        parser.error("--volume-musica requer --trilha.")
    if args.volume_musica is not None and not 1 <= args.volume_musica <= 100:
        parser.error("--volume-musica deve ser um inteiro de 1 a 100.")
    if args.cortes is not None and args.entrada is None:
        parser.error("--cortes requer --entrada.")
    if args.partes_visuais is not None and args.entrada is None:
        parser.error("--partes-visuais requer --entrada.")
    if args.nivelar_audio and args.sem_fala:
        parser.error("--nivelar-audio so pode ser usado no modo com fala.")
    if args.reduzir_ruido and args.sem_fala:
        parser.error("--reduzir-ruido so pode ser usado no modo com fala.")
    if args.legenda_dinamica and args.sem_fala:
        parser.error("--legenda-dinamica requer o modo com fala.")
    if args.sincronizar_batida and (not args.sem_fala or args.trilha is None):
        parser.error("--sincronizar-batida requer --sem-fala e --trilha.")
    for handle in (sys.stdout, sys.stderr):
        if hasattr(handle, "reconfigure"):
            handle.reconfigure(encoding="utf-8", errors="replace")
    try:
        folders = {name: ROOT / name for name in ("Brutos", "Prontos", "Processados", "Temp")}
        if os.environ.get("REELS_PRONTOS"):  # pasta escolhida pela pessoa em Configuracoes
            folders["Prontos"] = Path(os.environ["REELS_PRONTOS"])
        for folder in folders.values():
            folder.mkdir(parents=True, exist_ok=True)
        console = logging.StreamHandler(sys.stdout)
        logfile = RotatingFileHandler(ROOT / "editar_reels.log", maxBytes=5_000_000,
                                      backupCount=3, encoding="utf-8")
        logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s",
                            datefmt="%H:%M:%S", handlers=[console, logfile])
        with single_instance(ROOT / ".editar_reels.lock"):
            clear_leftovers(folders["Temp"], folders["Prontos"])
            jobs = select_jobs(folders["Brutos"], args.entrada)
            if not jobs:
                LOG.info("Nenhum vídeo, foto ou pasta de partes em %s.", folders["Brutos"])
                return 0
            names = Counter(output_name(job).casefold() for job in jobs)
            reference_profile = read_reference_profile(args.perfil_referencia) if args.perfil_referencia is not None else None
            caption_style = read_caption_style(args.estilo_legenda) if args.estilo_legenda is not None else None
            visual_parts = read_visual_parts(args.partes_visuais, jobs[0]) if args.partes_visuais is not None else frozenset()
            job_speech, has_video = {}, False
            for source in jobs:
                try:
                    parts = source_parts(source)
                    has_video = has_video or any(part.suffix.casefold() in VIDEO_SUFFIXES for part in parts)
                    job_speech[source] = not args.sem_fala and any(
                        part.suffix.casefold() in VIDEO_SUFFIXES and part.name.casefold() not in visual_parts
                        for part in parts)
                except (OSError, ValueError):
                    # Uma pasta invalida continua sendo relatada no loop por
                    # entrada, sem impedir a edicao das demais do lote.
                    has_video = True
                    job_speech[source] = not args.sem_fala
            needs_voice = any(job_speech.values())
            explicit_framing = {"preencher": "cover", "centro": "cover", "inteiro": "fit", "pessoa": "subject"}.get(args.enquadramento)
            effective_framing = explicit_framing or (reference_profile["framing"] if reference_profile is not None else "cover")
            checkpoint = None
            if needs_voice:
                checkpoint = (args.arquivo_modelo or ROOT / "Modelos" / f"{args.modelo}.pt").resolve()
                if checkpoint.suffix.lower() != ".pt" or not checkpoint.is_file():
                    raise FileNotFoundError(
                        f"Modelo local nao encontrado: {checkpoint}. Copie o arquivo .pt para essa pasta "
                        "ou informe --arquivo-modelo. O script offline nao faz downloads."
                    )
            encoder, inspector = preflight()
            if args.filtro != "Original" and "lut3d" not in filter_names(encoder):
                raise RuntimeError("O filtro de cor requer o filtro lut3d do FFmpeg.")
            if args.reduzir_ruido and needs_voice:
                from reels_denoise import check_install
                check_install(ROOT)
            if effective_framing in {"fit", "subject"} and not {"gblur", "overlay"} <= filter_names(encoder):
                raise RuntimeError("Mostrar a imagem inteira requer os filtros gblur e overlay do FFmpeg.")
            if effective_framing == "subject" and has_video:
                plugin_command("subject")
            if args.sincronizar_batida:
                plugin_command("beat")
            cut_options = {"reference_profile": reference_profile} if reference_profile is not None else {}
            cuts = read_manual_cuts(args.cortes, jobs[0], inspector, **cut_options) if args.cortes is not None else None
            if args.nivelar_audio and needs_voice and not {"dynaudnorm", "alimiter"} <= filter_names(encoder):
                raise RuntimeError("Nivelamento requer os filtros dynaudnorm e alimiter do FFmpeg.")
            soundtrack = args.trilha.resolve(strict=True) if args.trilha is not None else None
            if soundtrack is not None:
                if not soundtrack.is_file() or str(soundtrack).startswith("\\\\"):
                    raise ValueError("--trilha deve apontar para um arquivo de audio local.")
                stream(probe(inspector, soundtrack), "audio")
                required = {"afade", "alimiter", "volume", "aformat"}
                if needs_voice:
                    required.update({"sidechaincompress", "amix", "asplit"})
                if not required <= filter_names(encoder):
                    raise RuntimeError("A build do FFmpeg nao possui os filtros necessarios para mixar a trilha.")
            model = None
            if needs_voice:
                try:
                    import torch
                    import whisper
                except ImportError as exc:
                    raise RuntimeError("Instale dependencias: py -3.11 -m pip install --upgrade openai-whisper") from exc
                device = args.dispositivo
                if device == "auto":
                    device = "cuda" if torch.cuda.is_available() else "cpu"
                if device == "cuda" and not torch.cuda.is_available():
                    raise RuntimeError("CUDA indisponivel neste PyTorch. Use --dispositivo cpu.")
                LOG.info("Carregando Whisper local %s em %s...", checkpoint.name, device)
                # O caminho de arquivo existente, em vez do nome 'small'/'base',
                # obriga o Whisper a carregar o checkpoint sem tentar download.
                model = Listener(lambda: whisper.load_model(str(checkpoint), device=device), device)
            failures = 0
            for source in jobs:
                try:
                    if names[output_name(source).casefold()] > 1:
                        raise ValueError(f"Mais de uma entrada geraria {output_name(source)}. Renomeie uma delas.")
                    options = {}
                    if args.resolucao != DEFAULT_RESOLUTION:
                        options["resolution"] = args.resolucao
                    if args.transicao != "auto":
                        options["transition"] = args.transicao
                    if args.filtro != "Original":
                        options.update(color_filter=args.filtro, filter_strength=args.forca_filtro)
                    if not job_speech[source]:
                        options.update(no_speech=True, soundtrack=soundtrack)
                    elif soundtrack is not None:
                        options["soundtrack"] = soundtrack
                    if args.volume_musica is not None:
                        options["music_volume"] = args.volume_musica
                    if cuts is not None:
                        options["cuts"] = cuts
                    if visual_parts:
                        options["visual_parts"] = visual_parts
                    if args.nivelar_audio and job_speech[source]:
                        options["normalize_audio"] = True
                    if args.reduzir_ruido and job_speech[source]:
                        options["reduce_noise"] = True
                    if explicit_framing is not None:
                        options["framing"] = explicit_framing
                    if reference_profile is not None:
                        options["reference_profile"] = reference_profile
                    if args.sincronizar_batida:
                        options["beat_sync"] = True
                    if args.legenda_dinamica and job_speech[source]:
                        options["highlight"] = True
                    if caption_style is not None and job_speech[source]:
                        options["caption_style"] = caption_style
                    process_video(source, model, encoder, inspector,
                                  folders["Prontos"], folders["Processados"], folders["Temp"], **options)
                except Exception:
                    failures += 1
                    LOG.exception("Falha ao processar %s. O lote continuara.", source.name)
            LOG.info("Lote finalizado: %d concluido(s), %d falha(s).", len(jobs) - failures, failures)
            return 1 if failures else 0
    except KeyboardInterrupt:
        LOG.warning("Execucao interrompida. O bruto do video em andamento foi preservado.")
        return 130
    except Exception as exc:
        if logging.getLogger().handlers:
            LOG.exception("Erro: %s", exc)
        else:
            print(f"Erro: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    lower_priority()
    raise SystemExit(main())
