"""Extras do "Cortar vídeo": pausas, texto na tela, música, narração e processos leves. Só motor, sem janela."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
from functools import lru_cache
import os
from pathlib import Path
from queue import Full, Queue
import subprocess
from threading import Event, Thread
import wave

import numpy as np
from PIL import Image

import reels_photo_edit

MAX_TEXTS = 5
CORES = max(1, (os.cpu_count() or 2) // 2)  # o FFmpeg usa no máximo metade do processador
LOW = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
# Pausa mínima para tirar e folga deixada junto da fala, em segundos.
PAUSES = {"Pouco": (1.2, .30), "Médio": (.7, .20), "Muito": (.4, .12)}


@dataclass(frozen=True)
class Title:
    """Um texto na tela; os tempos são os do vídeo pronto."""
    content: str = "Seu texto"
    start: float = 0.0
    end: float = 5.0
    x: float = .5
    y: float = .8
    size: int = 8
    font: str = "Arial"
    color: str = "#ffffff"
    look: str = "contorno"
    enter: str = ""  # animação de entrada e de saída (reels_cut_motion)
    leave: str = ""
    follow: tuple = ()


@dataclass(frozen=True)
class Music:
    path: Path
    volume: int = 40
    duck: bool = True  # abaixa sozinha quando há fala
    fade: bool = True


@dataclass(frozen=True)
class Voice:
    path: Path  # WAV gravado junto com o vídeo, começando no instante zero
    volume: int = 100


@dataclass(frozen=True)
class Effect:
    """Um som curto num momento do vídeo pronto."""
    path: Path
    start: float = 0.0
    volume: int = 80
    name: str = ""


@dataclass(frozen=True)
class Speech:
    """Uma fala pronta (WAV) num momento do vídeo pronto; a música abaixa enquanto ela toca."""
    path: Path
    start: float = 0.0
    volume: int = 100
    text: str = ""


def wav_seconds(path: Path) -> float:
    try:
        with wave.open(str(path), "rb") as sound:
            return sound.getnframes() / sound.getframerate()
    except (OSError, EOFError, wave.Error):
        return 0.0


# ---------------------------------------------------------------- processos leves
def tame(process: subprocess.Popen) -> subprocess.Popen:
    """Prioridade abaixo do normal e só metade dos núcleos: o computador continua respondendo."""
    if os.name == "nt":
        kernel = ctypes.windll.kernel32
        kernel.SetPriorityClass(ctypes.c_void_p(int(process._handle)), 0x4000)
        if (os.cpu_count() or 2) <= 64:
            kernel.SetProcessAffinityMask(ctypes.c_void_p(int(process._handle)), ctypes.c_size_t((1 << CORES) - 1))
    return process


def start(command, **options) -> subprocess.Popen:
    options.setdefault("stdin", subprocess.DEVNULL)
    return tame(subprocess.Popen([str(part) for part in command], creationflags=LOW, **options))


# ---------------------------------------------------------------- texto
def visible(title: Title, moment: float) -> bool:
    return bool(title.content.strip()) and title.start <= moment < title.end


@lru_cache(maxsize=2 * MAX_TEXTS)  # poucos desenhos guardados: a memória não cresce
def _drawn(content, x, y, size, font, color, look, width, height) -> Image.Image:
    text = reels_photo_edit.Text(content=content, x=x, y=y, size=size, font=font, color=color, look=look)
    return reels_photo_edit.write_text(Image.new("RGBA", (width, height), (0, 0, 0, 0)), text)


def layer(title: Title, size: tuple[int, int]) -> Image.Image:
    """O texto sozinho, em fundo transparente, do tamanho do quadro."""
    return _drawn(title.content, title.x, title.y, title.size, title.font, title.color, title.look, *size)


def written(image: Image.Image, titles) -> Image.Image:
    for title in titles:
        over = layer(title, image.size)
        image = image.copy()
        image.paste(over, (0, 0), over)
    return image


# ---------------------------------------------------------------- pausas
def pauses(heard, seconds: float, strength: str = "Médio") -> list[tuple[float, float]] | None:
    """Trechos em silêncio para tirar. None quando o som não tem pausas de verdade (música contínua)."""
    if not heard:
        return None
    _power, level, loud = heard
    if np.percentile(level, 10) > -32:  # nunca fica quieto: é música ou barulho, não dá para retalhar
        return None
    shortest, spare = PAUSES[strength]
    quiet = np.concatenate(([False], level < loud, [False]))
    edges = np.flatnonzero(quiet[1:] != quiet[:-1])
    runs: list[list[int]] = []
    for first, last in zip(edges[::2], edges[1::2]):
        if runs and first - runs[-1][1] <= 3:  # estalo curtinho não interrompe a pausa
            runs[-1][1] = last
        else:
            runs.append([first, last])
    found = []
    for first, last in runs:
        begin, end = first / 100, min(seconds, last / 100)
        if last >= len(level) - 2:
            end = seconds
        if end - begin < shortest:
            continue
        begin += spare if begin > .05 else 0
        end -= spare if end < seconds - .05 else 0
        if end - begin >= .2:
            found.append((round(float(begin), 3), round(float(end), 3)))
    return found


# ---------------------------------------------------------------- som
def mix(base: str, look, offset: float, whole: float, length: float, first_input: int):
    """Entradas e filtros que juntam música e narração ao som ``base``; devolve (entradas, filtros, saída)."""
    inputs, chains, parts = [], [], []
    shape = "aresample=48000,aformat=channel_layouts=stereo"
    window = f"atrim=start={offset:.6f}:end={offset + length:.6f},asetpts=PTS-STARTPTS"
    number = first_input
    voice_keys = []
    talking = []  # a narração gravada e as falas prontas
    if look.voice:
        inputs += ["-i", str(look.voice.path)]
        talking.append(f"[{number}:a:0]{shape},apad,{window},volume={look.voice.volume / 100:.2f}")
        number += 1

    def placed(item, label: str) -> str | None:
        """Um som que começa num momento do vídeo, cortado para o pedaço que está sendo salvo."""
        nonlocal number
        head, wait = max(0.0, offset - item.start), max(0.0, item.start - offset)
        seconds = wav_seconds(item.path)
        if wait >= length or (seconds and head >= seconds):
            return None
        inputs.extend(("-i", str(item.path)))
        chain = (f"[{number}:a:0]{shape},atrim=start={head:.6f},asetpts=PTS-STARTPTS,"
                 f"adelay={round(wait * 1000)}:all=1,apad,atrim=end={length:.6f},volume={item.volume / 100:.2f}")
        number += 1
        return chain

    talking += [chain for chain in (placed(item, "fala") for item in look.speeches) if chain]
    if talking:
        uses = 1 + 1 + bool(look.music and look.music.duck)
        outputs = f"asplit={uses}" + "".join(f"[voz{i}]" for i in range(uses))
        if len(talking) == 1:
            chains.append(f"{talking[0]},{outputs}")
        else:
            chains += [f"{chain}[fala{i}]" for i, chain in enumerate(talking)]
            chains.append("".join(f"[fala{i}]" for i in range(len(talking)))
                          + f"amix=inputs={len(talking)}:normalize=0:duration=longest,{outputs}")
        parts.append("[voz0]")
        voice_keys = [f"[voz{i}]" for i in range(1, uses)]
    for index, item in enumerate(look.effects):
        chain = placed(item, "efeito")
        if chain:
            chains.append(f"{chain}[efeito{index}]")
            parts.append(f"[efeito{index}]")
    ducking = bool(look.music and look.music.duck)
    if voice_keys:  # o som do vídeo abaixa enquanto a pessoa fala
        chains.append(f"{base}{voice_keys[0]}sidechaincompress=threshold=0.02:ratio=12:attack=10:release=350[baixo]")
        base = "[baixo]"
    if ducking:
        chains.append(f"{base}asplit[comsom][chave]")
        base = "[comsom]"
        key = "[chave]"
        if len(voice_keys) > 1:
            chains.append(f"[chave]{voice_keys[1]}amix=inputs=2:normalize=0[chaves]")
            key = "[chaves]"
    parts.insert(0, base)
    if look.music:
        music = look.music
        inputs += ["-stream_loop", "-1", "-i", str(music.path)]  # repete se for curta
        steps = [f"[{number}:a:0]{shape}", window, f"volume={music.volume / 100:.2f}"]
        if music.fade:
            soft = min(1.5, whole / 3)
            # apagar no começo e no fim do vídeo inteiro, não de cada parte
            steps.append(f"asetpts=PTS+{offset:.6f}/TB,afade=t=in:d={soft:.3f},"
                         f"afade=t=out:st={whole - soft:.6f}:d={soft:.3f},asetpts=PTS-{offset:.6f}/TB")
        chains.append(",".join(steps) + ("[musica]" if ducking else "[fundo]"))
        if ducking:
            chains.append(f"[musica]{key}sidechaincompress=threshold=0.03:ratio=8:attack=20:release=500[fundo]")
        parts.append("[fundo]")
    chains.append("".join(parts) + f"amix=inputs={len(parts)}:normalize=0:duration=first,"
                  "alimiter=limit=0.97:level=false:latency=true[mixed]")
    return inputs, chains, "[mixed]"


def presence(made: np.ndarray, added: np.ndarray, rate: int = 8000) -> float:
    """Quanto do som ``added`` está dentro de ``made`` (1 = no volume original)."""
    size = min(len(made), len(added))
    if size < rate // 4:
        return 1.0
    made, added = made[:size].astype(np.float64), added[:size].astype(np.float64)
    power = float(added @ added)
    if power < 1e-6 * size:
        return 1.0  # trecho mudo: não há o que procurar
    length = 1 << (2 * size - 1).bit_length()
    related = np.fft.irfft(np.fft.rfft(made, length) * np.conj(np.fft.rfft(added, length)), length)
    lag = rate // 10
    return float(np.abs(np.concatenate((related[:lag], related[-lag:]))).max() / power)


def save_wav(raw: Path, target: Path, skip: float, seconds: float) -> float:
    """PCM 16 bits estéreo 48 kHz para WAV, pulando o que veio antes do vídeo. Devolve o volume de pico."""
    peak, left = 0, int(seconds * 48000) * 4
    with open(raw, "rb") as source, wave.open(str(target), "wb") as out:
        out.setnchannels(2)
        out.setsampwidth(2)
        out.setframerate(48000)
        source.seek(max(0, int(skip * 48000)) * 4)
        while left > 0:
            data = source.read(min(left, 1 << 18))
            data = data[:len(data) // 4 * 4]
            if not data:
                break
            out.writeframes(data)
            left -= len(data)
            peak = max(peak, int(np.abs(np.frombuffer(data, np.int16).astype(np.int32)).max()))
    return peak / 32768


# ---------------------------------------------------------------- prévia do vídeo pronto
class Playback:
    """Quadros do vídeo como vai ficar (cortes e velocidade), sem som, para narrar por cima."""

    FPS = 15

    def __init__(self, encoder: Path, pieces, width: int, height: int):
        """``pieces``: (arquivo, começo, fim, conversão de cor, velocidade, segundos parado), em ordem."""
        inputs, chains, labels = [], [], ""
        for index, (path, begin, end, color, speed, still) in enumerate(pieces):
            inputs += ["-threads", "2", "-ss", f"{begin:.6f}", "-t", f"{end - begin if not still else 0.5:.6f}", "-i", path]
            timing = f"setpts=(PTS-STARTPTS)/{speed},fps={self.FPS}"
            if still:
                timing = (f"setpts=PTS-STARTPTS,fps={self.FPS},trim=end_frame=1,"
                          f"tpad=stop_mode=clone:stop={max(0, round(still * self.FPS) - 1)}")
            chains.append(f"[{index}:V:0]{timing},scale={width}:{height}:"
                          f"force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,"
                          f"{color},format=rgb24[v{index}]")
            labels += f"[v{index}]"
        chains.append(f"{labels}concat=n={len(pieces)}:v=1:a=0[v]")
        self.size = width * height * 3
        self.frames: Queue = Queue(maxsize=6)
        self.stopped = Event()
        self.process = start([encoder, "-v", "error", "-nostdin", "-filter_complex_threads", "2", *inputs,
                              "-filter_complex", ";".join(chains), "-map", "[v]", "-pix_fmt", "rgb24",
                              "-f", "rawvideo", "-"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.thread = Thread(target=self._read, daemon=True)
        self.thread.start()

    def _read(self) -> None:
        index = 0
        try:
            while not self.stopped.is_set():
                data = self.process.stdout.read(self.size)
                if len(data) != self.size:
                    break
                while not self.stopped.is_set():
                    try:
                        self.frames.put((index / self.FPS, data), timeout=.1)
                        break
                    except Full:
                        pass
                index += 1
        except (OSError, ValueError):
            pass

    def stop(self) -> None:
        self.stopped.set()
        try:
            self.process.kill()
            self.process.wait(3)
            self.process.stdout.close()
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
