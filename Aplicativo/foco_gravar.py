"""Motor do Foco, o gravador de tela do Reels Studio. Não tem janela: a janela é ``foco_app.pyw``.

Cada gravação vive numa pasta ``Temp\\foco_<nome>`` até ficar pronta: um ou mais trechos de vídeo em MKV
(cada pausa começa outro), o som em PCM cru, o caminho do mouse e ``sessao.json``. Nada disso depende de
fechar direito, então uma queda perde no máximo os últimos segundos: ``unfinished`` acha a pasta e
``finish`` monta o MP4. O MP4 sai na pasta Downloads com o mesmo nome da extensão Foco, e por isso
aparece sozinho em "Gravações da Foco" no Cortar vídeo.

Imagem: FFmpeg (ddagrab para tela e área, gfxcapture para janela, gdigrab de reserva).
Câmera, desenhos e teclas: ``foco_camera`` e ``foco_marcas``, carregados só quando a pessoa usa.
Som: WASAPI por ctypes. Os dois são alinhados pelo relógio do Windows (QPC).
"""

from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor
import ctypes
from ctypes import POINTER, byref, c_int32, c_int64, c_uint32, c_uint64, c_void_p, c_wchar_p, wintypes
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import io
import json
import math
import os
from pathlib import Path
import queue
import re
import secrets
import shutil
import subprocess
from threading import Event, Lock, RLock, Thread
import time
import uuid

import numpy as np
from PIL import Image

import reels_places

ROOT = Path(__file__).resolve().parent.parent
RATE = 48000
PREFIX = "foco_Foco-"
STAMPS = 40  # imagens usadas para achar a hora do início
NO_WINDOW = 0x08000000
MIN_FREE = 1 << 30  # abaixo disto a gravação para sozinha, para sobrar espaço para o MP4
SIZES = {"original": None, "720": (1280, 720), "1080": (1920, 1080)}
ZOOMS = ("nao", "clique", "mouse")
SHAPES = {"Qualquer formato": None, "Reels e Story": (9, 16), "Quadrado": (1, 1), "YouTube": (16, 9)}
QUALITIES = ("leve", "boa", "maxima")
LIGHT = 1280, 720  # na qualidade Leve a imagem já é gravada deste tamanho para baixo


class FocoError(RuntimeError):
    """Mensagem pronta para mostrar à pessoa."""


@dataclass(frozen=True)
class Source:
    kind: str  # "tela", "janela" ou "area"
    name: str  # texto mostrado à pessoa
    rect: tuple[int, int, int, int]  # esquerda, topo, largura, altura em pixels reais
    monitor: str = ""  # \\.\DISPLAY1
    hwnd: int = 0


@dataclass(frozen=True)
class Options:
    fps: int = 30
    cursor: bool = True
    system: bool = True  # som do computador
    mic: str = ""  # código do microfone; "" não grava, "padrao" usa o do Windows
    zoom: str = "nao"
    clicks: bool = False
    size: str = "original"
    quality: str = "boa"
    camera: str = ""  # código da câmera; "" não grava
    camera_size: str = "media"
    camera_shape: str = "bolinha"
    camera_mirror: bool = True
    camera_x: float = 1.0  # meio da câmera, em parte da imagem; é presa para caber inteira
    camera_y: float = 1.0
    keys: bool = False  # mostrar atalhos e teclas especiais, nunca o que é digitado
    click_color: str = "#ff3b3b"
    click_size: float = 1.0
    zoom_power: float = 1.0  # 1 = o normal
    split: bool = False  # guardar também o som do jogo e a voz separados

    def __post_init__(self):
        if self.fps not in (30, 60) or self.zoom not in ZOOMS or self.size not in SIZES or self.quality not in QUALITIES:
            raise FocoError("Um dos ajustes não vale mais. Abra a engrenagem e escolha de novo.")


@dataclass
class Check:
    ok: bool
    text: str


@dataclass
class Result:
    path: Path
    seconds: float
    checks: list[Check] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(check.ok for check in self.checks)


# ---------- Windows ----------
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
ole32 = ctypes.WinDLL("ole32")
user32.GetWindowTextW.argtypes = [c_void_p, c_wchar_p, ctypes.c_int]
user32.GetClientRect.argtypes = [c_void_p, POINTER(wintypes.RECT)]
user32.ClientToScreen.argtypes = [c_void_p, POINTER(wintypes.POINT)]
user32.GetWindowLongW.argtypes = [c_void_p, ctypes.c_int]
for _name in ("IsWindow", "IsIconic", "IsWindowVisible", "SetForegroundWindow", "GetWindowTextLengthW"):
    getattr(user32, _name).argtypes = [c_void_p]
user32.GetForegroundWindow.restype = user32.WindowFromPoint.restype = c_void_p
user32.WindowFromPoint.argtypes = [wintypes.POINT]
user32.ShowWindow.argtypes = [c_void_p, ctypes.c_int]
user32.GetWindowThreadProcessId.argtypes = [c_void_p, POINTER(wintypes.DWORD)]
kernel32.CreateJobObjectW.restype = c_void_p
kernel32.CreateJobObjectW.argtypes = [c_void_p, c_wchar_p]
kernel32.SetInformationJobObject.argtypes = [c_void_p, ctypes.c_int, c_void_p, wintypes.DWORD]
kernel32.AssignProcessToJobObject.argtypes = [c_void_p, c_void_p]
_FREQUENCY = c_int64()
kernel32.QueryPerformanceFrequency(byref(_FREQUENCY))


def qpc() -> float:
    """Relógio comum do som, da imagem e do mouse, em segundos."""
    value = c_int64()
    kernel32.QueryPerformanceCounter(byref(value))
    return value.value / _FREQUENCY.value


def _filetime() -> int:
    value = c_uint64()
    kernel32.GetSystemTimeAsFileTime(byref(value))
    return value.value


def _clock_offset() -> float:
    """Quanto somar à hora do Windows (segundos desde 1970) para chegar em ``qpc``."""
    first = _filetime()
    limit = qpc() + 0.05
    while (now := _filetime()) == first and qpc() < limit:
        pass
    return qpc() - (now / 1e7 - 11644473600)


def monitors() -> list[Source]:
    class Info(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("full", wintypes.RECT), ("work", wintypes.RECT),
                    ("flags", wintypes.DWORD), ("device", ctypes.c_wchar * 32)]

    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_int, c_void_p, c_void_p, POINTER(wintypes.RECT), c_void_p)
    def each(handle, _dc, _rect, _data):
        info = Info()
        info.size = ctypes.sizeof(info)
        if user32.GetMonitorInfoW(c_void_p(handle), byref(info)):
            box = info.full
            found.append((not info.flags & 1, box.left, box.top, info.device,
                          (box.left, box.top, box.right - box.left, box.bottom - box.top)))
        return 1

    user32.EnumDisplayMonitors(None, None, each, None)
    result = []
    for number, (_other, _x, _y, device, rect) in enumerate(sorted(found), 1):
        result.append(Source("tela", "Tela inteira" if len(found) == 1 else f"Tela {number}" + (" (principal)" if number == 1 else ""), rect, device))
    return result


def client_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    box, corner = wintypes.RECT(), wintypes.POINT()
    if not user32.GetClientRect(hwnd, byref(box)) or not user32.ClientToScreen(hwnd, byref(corner)):
        return None
    return corner.x, corner.y, box.right, box.bottom


def windows() -> list[Source]:
    """Janelas que a pessoa enxerga, na ordem em que estão na tela, menos as do próprio Foco."""
    found = []
    dwm = ctypes.windll.dwmapi

    @ctypes.WINFUNCTYPE(ctypes.c_int, c_void_p, c_void_p)
    def each(handle, _data):
        owner, hidden = wintypes.DWORD(), c_int32()
        user32.GetWindowThreadProcessId(handle, byref(owner))
        dwm.DwmGetWindowAttribute(c_void_p(handle), 14, byref(hidden), 4)  # janelas suspensas da Store
        length = user32.GetWindowTextLengthW(handle)
        if (user32.IsWindowVisible(handle) and length and not hidden.value and owner.value != os.getpid()
                and not user32.GetWindowLongW(handle, -20) & 0x80):  # WS_EX_TOOLWINDOW
            text = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(handle, text, length + 1)
            rect = client_rect(handle)
            if text.value.strip() and text.value != "Program Manager" and rect and (
                    user32.IsIconic(handle) or min(rect[2:]) >= 64):
                found.append(Source("janela", text.value.strip(), rect, "", handle))
        return 1

    user32.EnumWindows(each, None)
    return found


def area(rect: tuple[int, int, int, int]) -> Source:
    """Área desenhada com o mouse, presa ao monitor em que está a maior parte dela."""
    x, y, width, height = rect

    def shared(screen):
        left, top, wide, high = screen.rect
        return (max(0, min(x + width, left + wide) - max(x, left))
                * max(0, min(y + height, top + high) - max(y, top)))

    screen = max(monitors(), key=shared)
    left, top, wide, high = screen.rect
    x0, y0 = max(x, left), max(y, top)
    width, height = (min(x + width, left + wide) - x0) // 2 * 2, (min(y + height, top + high) - y0) // 2 * 2
    if width < 64 or height < 64:
        raise FocoError("Essa parte é pequena demais. Marque uma maior.")
    return Source("area", f"Área de {width} × {height}", (x0, y0, width, height), screen.monitor)


def own_window(hwnd: int | None) -> bool:
    """Esta janela é do próprio Foco?"""
    owner = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, byref(owner))
    return owner.value == os.getpid()


def hide_from_capture(hwnd: int) -> bool:
    """A janela continua na tela, mas não entra na gravação (Windows 10 2004 em diante)."""
    user32.SetWindowDisplayAffinity.argtypes = [c_void_p, wintypes.DWORD]
    return bool(user32.SetWindowDisplayAffinity(hwnd, 0x11))


# ---------- COM ----------
class Guid(ctypes.Structure):
    _fields_ = [("data", ctypes.c_ubyte * 16)]

    def __init__(self, text: str):
        super().__init__((ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(text).bytes_le))


class Com:
    """Ponteiro COM com chamada pelo número do método na tabela."""

    def __init__(self, pointer):
        self.pointer = pointer if isinstance(pointer, c_void_p) else c_void_p(pointer)

    def raw(self, index: int, *args) -> int:
        table = ctypes.cast(self.pointer, POINTER(POINTER(c_void_p)))[0]
        kinds = [type(arg) if isinstance(arg, ctypes._SimpleCData) else c_void_p for arg in args]
        return ctypes.WINFUNCTYPE(c_int32, c_void_p, *kinds)(table[index])(self.pointer, *args)

    def call(self, index: int, *args) -> None:
        code = self.raw(index, *args)
        if code < 0:
            raise OSError(f"COM {index}: 0x{code & 0xFFFFFFFF:08X}")

    def child(self, index: int, *args) -> "Com":
        made = c_void_p()
        self.call(index, *args, byref(made))
        return Com(made)

    def release(self) -> None:
        if self.pointer:
            self.raw(2)
            self.pointer = c_void_p()


def _outputs() -> dict[str, tuple[int, int]]:
    """Nome do monitor -> (placa de vídeo, saída), como o ddagrab numera."""
    found, made = {}, c_void_p()
    if ctypes.windll.dxgi.CreateDXGIFactory1(byref(Guid("770aae78-f26f-4dba-a829-253c83d1b387")), byref(made)) < 0:
        return found
    factory = Com(made)
    for card in range(16):
        adapter = c_void_p()
        if factory.raw(12, c_uint32(card), byref(adapter)) < 0:
            break
        adapter = Com(adapter)
        for number in range(16):
            output = c_void_p()
            if adapter.raw(7, c_uint32(number), byref(output)) < 0:
                break
            output, text = Com(output), ctypes.create_string_buffer(96)  # DXGI_OUTPUT_DESC
            if output.raw(7, ctypes.cast(text, c_void_p)) >= 0:
                found[text.raw[:64].decode("utf-16-le").split("\0")[0]] = card, number
            output.release()
        adapter.release()
    factory.release()
    return found


# ---------- som ----------
_ENUMERATOR = "bcde0395-e52f-467c-8e3d-c4579291692e", "a95664d2-9614-4f35-a746-de8db63617e6"
_CLIENT, _CAPTURE, _RENDER = ("1cb9ad4c-dbfa-4c32-b178-c2f568a703b2", "c8adbd64-e71e-48a0-a4de-185c395cd317",
                              "f294acfc-3146-4483-a7bf-addca7c260e2")


def _enumerator() -> Com:
    ole32.CoInitializeEx(None, 0)
    made = c_void_p()
    if ole32.CoCreateInstance(byref(Guid(_ENUMERATOR[0])), None, 1, byref(Guid(_ENUMERATOR[1])), byref(made)) < 0:
        raise OSError("O som do Windows não respondeu.")
    return Com(made)


def _text(device: Com) -> tuple[str, str]:
    code = c_wchar_p()
    device.call(5, byref(code))
    value = code.value
    ole32.CoTaskMemFree(code)
    store = device.child(4, c_uint32(0))

    class Key(ctypes.Structure):
        _fields_ = [("guid", Guid), ("number", c_uint32)]

    class Variant(ctypes.Structure):
        _fields_ = [("kind", ctypes.c_ushort), ("pad", ctypes.c_ushort * 3), ("text", c_wchar_p), ("more", c_void_p)]

    key, variant = Key(Guid("a45c254e-df1c-4efd-8020-67d146a850e0"), 14), Variant()
    store.call(5, byref(key), byref(variant))
    name = variant.text or "Microfone"
    ole32.PropVariantClear(byref(variant))
    store.release()
    return value, name


def microphones() -> list[tuple[str, str]]:
    """(código, nome) dos microfones ligados; o padrão do Windows vem primeiro. Não abre nenhum."""
    try:
        enumerator = _enumerator()
        try:
            default = _text(enumerator.child(4, c_uint32(1), c_uint32(0)))[0]
        except OSError:
            default = ""
        group, amount, found = enumerator.child(3, c_uint32(1), c_uint32(1)), c_uint32(), []
        group.call(3, byref(amount))
        for index in range(amount.value):
            device = group.child(4, c_uint32(index))
            found.append(_text(device))
            device.release()
        group.release()
        enumerator.release()
    except OSError:
        return []
    return sorted(found, key=lambda item: item[0] != default)


class _Format(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("tag", ctypes.c_ushort), ("channels", ctypes.c_ushort), ("rate", c_uint32), ("bytes", c_uint32),
                ("block", ctypes.c_ushort), ("bits", ctypes.c_ushort), ("extra", ctypes.c_ushort)]


class Sound(Thread):
    """Grava uma fonte de som em PCM 16 bits estéreo, 48 kHz, contínuo a partir de ``begin``.

    O lugar de cada pacote vem da hora marcada pelo Windows. Falta de som vira silêncio, e a pequena
    diferença entre o relógio da placa de som e o do computador é absorvida aos poucos.
    """

    def __init__(self, path: Path | None, device: str | None):
        super().__init__(daemon=True)
        self.path, self.device = path, device  # aparelho None = som do computador; caminho None = só medir o volume
        self.begin = qpc()
        self.written = 0
        self.level = 0.0
        self.error = ""
        self.worst = 0.0  # maior ajuste de tempo, em segundos
        self.gaps = 0
        self.done = Event()

    safe = True  # grava de verdade no disco a cada 2 s

    def output(self):
        return open(self.path or os.devnull, "wb")

    def open(self):
        enumerator = _enumerator()
        loop = self.device is None
        try:
            if loop or self.device == "padrao":
                device = enumerator.child(4, c_uint32(0 if loop else 1), c_uint32(0))
            else:
                device = enumerator.child(5, c_wchar_p(self.device))
        finally:
            enumerator.release()
        sound = _Format(1, 2, RATE, RATE * 4, 4, 16, 0)

        def client(flags):
            made = device.child(3, byref(Guid(_CLIENT)), c_uint32(23), None)
            # O Windows converte para 48 kHz estéreo (AUTOCONVERTPCM + SRC_DEFAULT_QUALITY).
            made.call(3, c_uint32(0), c_uint32(flags | 0x88000000), c_int64(2_000_000), c_int64(0), byref(sound), None)
            return made

        parts = [device]
        try:
            render = None
            if loop:
                # Sem nada tocando o Windows não entrega som nenhum; um silêncio nosso mantém o fluxo.
                quiet = client(0)
                size = c_uint32()
                quiet.call(4, byref(size))
                render = quiet, quiet.child(14, byref(Guid(_RENDER))), size.value
                parts += [render[1], quiet]
                self.feed(render)
                quiet.call(10)
            capture = client(0x20000 if loop else 0)
            parts.append(capture)
            reader = capture.child(14, byref(Guid(_CAPTURE)))
            parts.append(reader)
            capture.call(10)
            return parts, reader, render
        except BaseException:
            for part in reversed(parts):
                part.release()
            raise

    @staticmethod
    def feed(render) -> None:
        client, writer, size = render
        used, place = c_uint32(), c_void_p()
        client.call(6, byref(used))
        if size > used.value:
            writer.call(3, c_uint32(size - used.value), byref(place))
            writer.call(4, c_uint32(size - used.value), c_uint32(2))

    def place(self, out, data: np.ndarray, when: float) -> None:
        """Escreve ``data`` no ponto da linha do tempo em que ele aconteceu."""
        off = round((when - self.begin) * RATE) - self.written
        if off < -len(data):
            return
        if not self.written or abs(off) > RATE // 20:  # início, ou buraco de mais de 50 ms
            if off > 0:
                if self.written:
                    self.gaps += 1
                for start in range(0, off, RATE):
                    out.write(bytes(4 * min(RATE, off - start)))
                self.written += off
            else:
                data = data[-off:]
        elif abs(off) > RATE // 250 and len(data) > 64:  # mais de 4 ms: estica ou encolhe sem ninguém ouvir
            self.worst = max(self.worst, abs(off) / RATE)
            count = len(data) + int(math.copysign(max(1, len(data) // 240), off))
            spots = np.linspace(0, len(data) - 1, count)
            data = np.stack([np.interp(spots, np.arange(len(data)), data[:, side]) for side in (0, 1)],
                            axis=1).round().astype(np.int16)
        out.write(data.tobytes())
        self.written += len(data)

    def run(self) -> None:
        last_flush = 0.0
        with self.output() as out:
            while not self.done.is_set():
                parts = []
                try:
                    parts, reader, render = self.open()
                    self.error = ""
                    while not self.done.wait(0.01):
                        if render:
                            self.feed(render)
                        waiting = c_uint32()
                        reader.call(5, byref(waiting))
                        while waiting.value:
                            data, count, flags = c_void_p(), c_uint32(), c_uint32()
                            index, when = c_uint64(), c_uint64()
                            reader.call(3, byref(data), byref(count), byref(flags), byref(index), byref(when))
                            amount = count.value
                            if flags.value & 2 or not data.value:
                                sound = np.zeros((amount, 2), np.int16)
                            else:
                                sound = np.frombuffer(ctypes.string_at(data.value, amount * 4), np.int16).reshape(-1, 2)
                            reader.call(4, c_uint32(amount))
                            if amount:
                                self.level = max(self.level * 0.9, int(np.abs(sound.astype(np.int32)).max()) / 32768)
                                stamp = qpc() - amount / RATE if flags.value & 4 else when.value / 1e7
                                self.place(out, sound, stamp)
                            reader.call(5, byref(waiting))
                        if self.path and self.safe and qpc() - last_flush > 2:
                            last_flush = qpc()
                            out.flush()
                            os.fsync(out.fileno())
                except OSError as exc:  # aparelho desligado ou trocado: tenta de novo, o buraco vira silêncio
                    self.error, self.level = str(exc), 0.0
                    self.done.wait(0.7)
                finally:
                    for part in reversed(parts):
                        part.release()

    def stop(self) -> None:
        self.done.set()
        self.join(3)


# ---------- mouse ----------
class Mouse(Thread):
    """Anota posição e cliques, em fração da área gravada. Não lê teclado. Cliques no próprio Foco não contam."""

    def __init__(self, path: Path, source: Source):
        super().__init__(daemon=True)
        self.path, self.source, self.done = path, source, Event()

    def run(self) -> None:
        point, before, last_flush = wintypes.POINT(), None, 0.0
        pressed, ours = 0, False
        first = self.source.rect
        with open(self.path, "w", encoding="ascii") as out:
            while not self.done.wait(0.008):
                box = client_rect(self.source.hwnd) if self.source.hwnd else first
                if not box or min(box[2:]) < 1 or not user32.GetCursorPos(byref(point)):
                    continue
                down = sum(bit for key, bit in ((1, 1), (2, 2)) if user32.GetAsyncKeyState(key) & 0x8001)
                if down and not pressed:  # barrinha, câmera e desenho não ganham o círculo do clique
                    ours = own_window(user32.WindowFromPoint(point))
                pressed = down
                if ours:
                    down = 0
                now = point.x, point.y, down, box
                if now != before:
                    before = now
                    out.write(f"{qpc():.4f} {(point.x - box[0]) / box[2]:.5f} {(point.y - box[1]) / box[3]:.5f} {down}\n")
                if qpc() - last_flush > 1:
                    last_flush = qpc()
                    out.flush()

    def stop(self) -> None:
        self.done.set()
        self.join(1)


# ---------- FFmpeg ----------
def _tool(root: Path, name: str = "ffmpeg") -> str:
    return str(Path(root) / "Ferramentas" / "ffmpeg" / f"{name}.exe")


def _call(command, timeout=120) -> bytes:
    done = subprocess.run([str(part) for part in command], capture_output=True, stdin=subprocess.DEVNULL,
                          timeout=timeout, creationflags=NO_WINDOW)
    if done.returncode:
        raise FocoError("Não consegui salvar. Veja se o computador tem espaço livre e tente de novo.") from RuntimeError(
            done.stderr.decode("utf-8", "replace")[-800:])
    return done.stdout


ENCODERS = {
    # (gravando, finalizando); Q é trocado pela nota de ``GRADE`` (menor = melhor)
    "h264_nvenc": (["-preset", "p4", "-rc", "vbr", "-cq", "Q", "-b:v", "0"], ["-preset", "p5", "-rc", "vbr", "-cq", "Q", "-b:v", "0"]),
    "h264_qsv": (["-preset", "veryfast", "-global_quality", "Q"], ["-preset", "medium", "-global_quality", "Q"]),
    "h264_amf": (["-quality", "speed", "-rc", "cqp", "-qp_i", "Q", "-qp_p", "Q"], ["-quality", "quality", "-rc", "cqp", "-qp_i", "Q", "-qp_p", "Q"]),
    "libx264": (["-preset", "ultrafast", "-crf", "Q", "-threads", "4"], ["-preset", "veryfast", "-crf", "Q", "-threads", "6"]),
}
GRADE = {"leve": "23", "boa": "18", "maxima": "13"}
RATES = {"leve": 0.10, "boa": 0.18, "maxima": 0.30}  # bits por ponto da imagem, para quem só aceita tamanho


def _codec(name: str, stage: int, quality: str) -> list[str]:
    return ["-c:v", name, *(GRADE[quality] if part == "Q" else part for part in ENCODERS[name][stage])]


_COLOUR = ["-pix_fmt", "yuv420p", "-bf", "0", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
           "-color_range", "tv"]
_chosen: dict[str, str] = {}


_direct: dict[str, str] = {}
_probing = RLock()
MATRICES = {"smpte170m": (0.299, 0.114), "bt709": (0.2126, 0.0722)}


def _straight(rate: float) -> list[str]:
    return ["-c:v", "h264_mf", "-hw_encoding", "1", "-rate_control", "cbr", "-b:v", str(max(2_000_000, round(rate))), "-pix_fmt", "d3d11", "-bf", "0"]


def _signed(matrix: str) -> str:
    """Escreve no vídeo o padrão de cor verdadeiro. Sem isto sai o da tela, e o preto fica cinza."""
    return f"setparams=colorspace={matrix}:range=tv:color_primaries=bt709:color_trc=bt709"


def direct(root: Path) -> str:
    """Gravar inteiro dentro da placa (NVIDIA, AMD ou Intel), pelo Windows: a imagem nem passa pelo processador.

    Devolve o padrão de cor que esta placa usa, medido numa imagem de teste, ou "" quando ela não faz isso.
    """
    with _probing:  # quem perguntar durante o teste espera a resposta, em vez de ouvir "não"
        key = str(root)
        if key not in _direct:
            _direct[key] = ""
            red, green, blue = 208 / 255, 32 / 255, 32 / 255
            try:
                made = _call([_tool(root), "-v", "error", "-init_hw_device", "d3d11va=tela", "-filter_hw_device", "tela", "-f", "lavfi", "-i",
                              "color=0xd02020:s=640x360:r=30:d=0.5", "-vf", "format=bgra,hwupload", *_straight(4_000_000), "-f", "matroska", "-"], timeout=15)
                raw = subprocess.run([_tool(root), "-v", "error", "-i", "-", "-f", "rawvideo", "-"], input=made, capture_output=True,
                                     timeout=15, creationflags=NO_WINDOW).stdout[-640 * 360 * 3 // 2:]
                seen = raw[640 * 180 + 320], raw[640 * 360 + 320 * 90 + 160], raw[640 * 360 + 320 * 270 + 160]
                for name, (kr, kb) in MATRICES.items():
                    light = kr * red + (1 - kr - kb) * green + kb * blue
                    right = 16 + 219 * light, 128 + 112 * (blue - light) / (1 - kb), 128 + 112 * (red - light) / (1 - kr)
                    if max(abs(a - b) for a, b in zip(seen, right)) < 4:
                        _direct[key] = name
            except (FocoError, subprocess.SubprocessError, OSError, IndexError):
                pass
        return _direct[key]


def encoder(root: Path) -> str:
    """A placa de vídeo codifica quando consegue de verdade; senão, o processador."""
    with _probing:  # quem perguntar durante o teste espera a resposta, em vez de ouvir "não"
        key = str(root)
        if key not in _chosen:
            _chosen[key] = "libx264"
            for name in ("h264_nvenc", "h264_qsv", "h264_amf"):
                try:
                    _call([_tool(root), "-v", "error", "-f", "lavfi", "-i", "testsrc=s=640x360:r=30:d=0.3", *_codec(name, 0, "boa"),
                           *_COLOUR, "-f", "null", "-"], timeout=15)
                    _chosen[key] = name
                    break
                except (FocoError, subprocess.SubprocessError, OSError):
                    continue
        return _chosen[key]


class _Job:
    """Se o Foco cair, o Windows encerra junto o FFmpeg: nunca fica gravando escondido."""

    def __init__(self):
        self.handle = kernel32.CreateJobObjectW(None, None)
        limits = (ctypes.c_ubyte * 144)()  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION em 64 bits
        ctypes.cast(ctypes.addressof(limits) + 16, POINTER(c_uint32))[0] = 0x2000  # KILL_ON_JOB_CLOSE
        kernel32.SetInformationJobObject(self.handle, 9, byref(limits), 144)

    def add(self, process) -> None:
        kernel32.AssignProcessToJobObject(self.handle, int(process._handle))


_job: _Job | None = None


def _start(command, **options) -> subprocess.Popen:
    global _job
    process = subprocess.Popen([str(part) for part in command], creationflags=NO_WINDOW, **options)
    _job = _job or _Job()
    _job.add(process)
    return process


def capture_command(root: Path, source: Source, options: Options, target: Path, *, spare: bool = False,
                    plain: bool = False, frames: int = 0) -> list[str]:
    """``plain``: sem gravar direto na placa. ``spare``: também sem ler a tela pela placa."""
    # As primeiras imagens anotam a hora do Windows e o próprio tempo no registro: é o que alinha o som.
    stamp = f"setpts='if(lt(N,{STAMPS}),PTS+0*print(RTCTIME,24)+0*print(T*1000000,24),PTS)'"
    colour = "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p" if not frames else "format=rgb24"
    cursor, x, y, width, height = int(options.cursor), *source.rect
    width, height = width // 2 * 2, height // 2 * 2
    command = [_tool(root), "-hide_banner", "-loglevel", "warning", "-stats_period", "0.5", "-progress", "pipe:1"]
    if source.kind == "janela":
        grab = (f"gfxcapture=hwnd={source.hwnd}:capture_cursor={cursor}:max_framerate={options.fps}:width=-2:height=-2"
                f":resize_mode=scale_aspect,hwdownload,format=bgra")
    else:
        card = None if spare else _outputs().get(source.monitor)
        if card is None:
            command += ["-f", "gdigrab", "-framerate", options.fps, "-draw_mouse", cursor, "-offset_x", x, "-offset_y", y,
                        "-video_size", f"{width}x{height}", "-i", "desktop"]
            grab = "[0:v]null"
        else:
            screen = next(item.rect for item in monitors() if item.monitor == source.monitor)
            command += ["-init_hw_device", f"d3d11va=tela:{card[0]}", "-filter_hw_device", "tela"]
            grab = (f"ddagrab=output_idx={card[1]}:framerate={options.fps}:draw_mouse={cursor}:offset_x={x - screen[0]}"
                    f":offset_y={y - screen[1]}:video_size={width}x{height},hwdownload,format=bgra")
    inside = not (spare or plain or frames or (source.kind != "janela" and card is None)) and width >= 256 and height >= 144 \
        and max(width, height) <= 4096 and direct(root)
    if inside:
        grab, colour = grab.removesuffix(",hwdownload,format=bgra"), _signed(inside)
    elif options.quality == "leve" and options.size != "1080" and not frames:
        wide, high = LIGHT if width >= height else LIGHT[::-1]
        if width * height > 1.3 * wide * high:  # diminuir só um pouco borra e ainda gasta mais
            colour = (f"scale={wide}:{high}:force_original_aspect_ratio=decrease:force_divisible_by=2:flags=fast_bilinear"
                      ":out_color_matrix=bt709:out_range=tv,format=yuv420p")
    if source.kind == "janela" and not frames:  # as imagens da janela chegam no ritmo do monitor
        stamp += f",fps={options.fps}"
    command += ["-filter_complex", f"{grab},{stamp},{colour}"]
    if frames:
        return [str(part) for part in [*command, "-frames:v", frames, "-update", "1", "-y", target]]
    if inside:
        codec = [*_straight(width * height * options.fps * RATES[options.quality]), "-colorspace", inside, *_COLOUR[6:]]
    else:
        codec = [*_codec("libx264" if spare else encoder(root), 0, options.quality), *_COLOUR]
    # Imagem-chave a cada 2 s, para cortar rápido, e blocos de 0,25 s: numa queda só o último bloco se perde.
    return [str(part) for part in [*command, *codec, "-g", options.fps * 2,
                                   "-cluster_time_limit", 250, "-flush_packets", 1, "-f", "matroska", "-y", target]]


def best_quality() -> str:
    """Leve quando o computador tem pouca memória ou poucos núcleos."""
    memory = (ctypes.c_uint64 * 8)()
    ctypes.cast(memory, POINTER(c_uint32))[0] = 64  # MEMORYSTATUSEX
    kernel32.GlobalMemoryStatusEx(memory)
    return "leve" if memory[1] < 6 << 30 or (os.cpu_count() or 4) <= 4 else "boa"


def new_name() -> str:
    now = datetime.now(timezone.utc)
    return f"Foco-{secrets.token_hex(3)}-{now:%Y-%m-%dT%H-%M-%S}-{now.microsecond // 1000:03}Z"


PLACES = {"videos": "", "fotos": ""}  # pastas escolhidas em Ajustes; vazia = Downloads


def place(kind: str = "videos") -> Path:
    """Onde salvar. A mesma pasta para os dois é separada em Vídeos e Fotos."""
    return reels_places.pick(kind, PLACES, downloads())


def downloads() -> Path:
    # A mesma conta de reels_cut.downloads_folder, sem carregar o editor inteiro.
    answer = c_wchar_p()
    if ctypes.windll.shell32.SHGetKnownFolderPath(byref(Guid("374de290-123f-4565-9164-39c4925e467b")), 0, None, byref(answer)) == 0:
        folder = Path(answer.value)
        ole32.CoTaskMemFree(answer)
    else:
        folder = Path.home() / "Downloads"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def recordings(amount: int) -> list[tuple[Path, float]]:
    """As gravações mais novas, com a hora de cada uma."""
    found = [(path, info.st_mtime) for path, info in _recorded()]
    return sorted(found, key=lambda item: item[1], reverse=True)[:amount]


def used() -> int:
    """Quantos bytes os vídeos do Foco ocupam."""
    return sum(info.st_size for _path, info in _recorded())


def _recorded() -> list:
    base = Path(PLACES["videos"]) if PLACES["videos"] else downloads()
    found = []
    for folder in reels_places.spread((downloads(), base, place())):
        for path in folder.glob("Foco-*"):
            try:
                if path.suffix.lower() in (".mp4", ".mkv", ".webm"):
                    found.append((path, path.stat()))
            except OSError:
                pass
    return found


def snapshot(root: Path, source: Source, *, cursor: bool = False, folder: Path | None = None) -> Path:
    """Foto da tela em PNG, na pasta das fotos."""
    target = (folder or place("fotos")) / f"{new_name()}.png"
    for spare in (False, True):
        try:
            _call(capture_command(root, source, Options(cursor=cursor), target, spare=spare, frames=1), timeout=15)
            if target.is_file() and target.stat().st_size:
                return target
        except (FocoError, subprocess.SubprocessError):
            pass
        if source.kind == "janela":
            break
    target.unlink(missing_ok=True)
    raise FocoError("Não consegui tirar a foto. Tente de novo.")


# ---------- gravação ----------
_saving = Lock()


def _save(folder: Path, data: dict) -> None:
    partial = folder / "sessao.part"
    with _saving, partial.open("w", encoding="utf-8") as out:
        json.dump(data, out, ensure_ascii=False)
        out.flush()
        os.fsync(out.fileno())
        out.close()
        os.replace(partial, folder / "sessao.json")


class Recorder:
    """Uma gravação. Os comandos voltam na hora; acompanhe por ``state``.

    state: "abrindo", "gravando", "pausando", "pausado", "parando", "parado" ou "erro" (texto em ``error``).
    """

    prefix, awake = PREFIX, True

    def __init__(self, root: Path, source: Source, options: Options, *, camera_side: int = 160):
        self.root, self.source, self.options = Path(root), source, options
        self.name = new_name()
        self.folder = self.root / "Temp" / f"{self.prefix}{self.name}"
        if shutil.disk_usage(self.root).free < 2 * MIN_FREE:
            raise FocoError("O computador está quase sem espaço. Apague algumas coisas e tente de novo.")
        self.folder.mkdir(parents=True)
        self.data = {"nome": self.name, "fonte": asdict(source), "ajustes": asdict(options), "trechos": []}
        _save(self.folder, self.data)
        self.state, self.error, self.note = "abrindo", "", ""
        self.sounds: dict[str, Sound] = {}
        self.rings: dict = {}  # só em foco_replay
        self.stats: dict[str, int] = {}
        self.begin = 0.0  # qpc da primeira imagem do trecho atual
        self.total = 0.0  # trechos já fechados
        self.process = self.mouse = self.camera = self.keys = self.notes = None
        self.camera_side = camera_side  # lado da imagem que a janela mostra
        self.spare = self.plain = False
        self.orders: queue.Queue[str] = queue.Queue()
        self.thread = Thread(target=self.run, daemon=True)
        self.thread.start()

    # -- para a janela
    def pause(self) -> None:
        self.orders.put("pausar")

    def resume(self) -> None:
        self.orders.put("continuar")

    def stop(self) -> None:
        self.orders.put("parar")

    def elapsed(self) -> float:
        return self.total + (max(0.0, qpc() - self.begin) if self.begin else 0.0)

    def asleep(self) -> bool:
        """O programa gravado está minimizado: a imagem fica parada até ele voltar."""
        return bool(self.source.hwnd and user32.IsIconic(self.source.hwnd))

    def move_camera(self, x: float, y: float) -> None:
        with (self.folder / "camera.txt").open("a", encoding="ascii") as out:
            out.write(f"[{qpc():.4f}, {x:.5f}, {y:.5f}]\n")

    def drawing(self):
        """Onde a janela anota os desenhos; o arquivo só nasce no primeiro risco."""
        if self.notes is None:
            from foco_marcas import Notes
            self.notes = Notes(self.folder / "desenhos.txt")
        return self.notes

    def level(self, name: str) -> float:
        sound = self.sounds.get(name)
        return sound.level if sound else 0.0

    # -- trabalho
    def run(self) -> None:
        ctypes.windll.winmm.timeBeginPeriod(1)
        # Sem isto o computador poderia dormir ou apagar a tela no meio.
        if self.awake:
            kernel32.SetThreadExecutionState(0x80000003)
        try:
            self.open()
            while True:
                try:
                    order = self.orders.get(timeout=0.25)
                except queue.Empty:
                    order = self.look()
                if order == "pausar" and self.state == "gravando":
                    self.state = "pausando"
                    self.close()
                    self.state = "pausado"
                elif order == "continuar" and self.state == "pausado":
                    self.state = "abrindo"
                    self.open()
                elif order == "parar":
                    self.state = "parando"
                    self.close()
                    self.state = "parado"
                    return
        except Exception as exc:
            try:
                self.close()
            except Exception:
                pass
            self.stop_keys()
            self.error = str(exc) if isinstance(exc, FocoError) else "A gravação parou sem querer. Tente gravar de novo."
            self.state = "parado" if self.total > 0 else "erro"
            if self.total <= 0:
                shutil.rmtree(self.folder, ignore_errors=True)
        finally:
            self.stop_keys()
            self.note = " ".join(text for text in (self.note, self.lost) if text)
            kernel32.SetThreadExecutionState(0x80000000)
            ctypes.windll.winmm.timeEndPeriod(1)

    def look(self) -> str | None:
        """Vigia a gravação entre um comando e outro."""
        if self.state == "gravando":
            if self.camera is not None:
                entry = self.data["trechos"][-1]["camera"]
                if self.camera.begin != entry["inicio"]:
                    entry["inicio"] = self.camera.begin
                    _save(self.folder, self.data)
                if self.camera.over.is_set():
                    self.lost = "A câmera desligou no meio. A gravação continuou sem ela."
            if self.process.poll() is not None:
                lived = qpc() - self.begin
                self.close()
                if self.source.hwnd and not user32.IsWindow(self.source.hwnd):
                    self.note = "O programa foi fechado, então parei de gravar ali."
                    return "parar"
                # Troca de resolução, tela de permissão do Windows ou de bloqueio: continua em outro trecho.
                self.fast = self.fast + 1 if lived < 3 else 0
                if self.fast >= 3:
                    raise FocoError("O Windows parou a gravação. Guardei o que já estava gravado.")
                self.state = "abrindo"
                self.open()
            if shutil.disk_usage(self.root).free < MIN_FREE:
                self.note = "O computador ficou quase sem espaço. Parei e guardei o que já estava gravado."
                return "parar"
        return None

    fast = 0
    lost = ""  # o que aconteceu com a câmera

    def open_camera(self, number: int) -> dict | None:
        """Liga a câmera antes da tela, para ela já estar no começo do vídeo. Se não ligar, a gravação segue."""
        import foco_camera
        file = f"{number:03}.camera.mkv"
        self.camera = foco_camera.Camera(self.root, self.options.camera, side=self.camera_side, mirror=self.options.camera_mirror,
                                         path=self.folder / file)
        limit = qpc() + 10
        while not self.camera.ready.wait(0.05) and not self.camera.over.is_set() and qpc() < limit and self.orders.empty():
            pass
        if self.camera.ready.is_set():
            return {"arquivo": file, "inicio": self.camera.begin}
        self.camera.stop()
        self.camera = None
        self.lost = "A câmera não ligou, então gravei sem ela. Veja se outro programa está usando a câmera."
        return None

    def new_sound(self, path: Path, device: str | None) -> Sound:
        return Sound(path, device)

    def new_mouse(self, path: Path):
        return Mouse(path, self.source)

    def command(self, piece: dict) -> list[str]:
        return capture_command(self.root, self.source, self.options, self.folder / piece["video"], spare=self.spare, plain=self.plain)

    def open(self) -> None:
        if self.source.hwnd:
            if not user32.IsWindow(self.source.hwnd):
                raise FocoError("Esse programa foi fechado. Escolha outro na lista.")
        number = len(self.data["trechos"]) + 1
        piece = {"video": f"{number:03}.mkv", "som": {}, "mouse": f"{number:03}.mouse"}
        if self.options.camera:
            seen = self.open_camera(number)
            if seen:
                piece["camera"] = seen
        if self.options.keys:
            if self.keys is None:
                from foco_marcas import Keys
                self.keys = Keys(self.folder / "teclas.txt")
                self.keys.start()
        self.sounds = {}
        for name, device in (("sistema", None if self.options.system else ""), ("mic", self.options.mic)):
            if device != "":
                file = f"{number:03}.{name}.pcm"
                self.sounds[name] = self.new_sound(self.folder / file, device)
                self.rings[file] = getattr(self.sounds[name], "ring", None)
                self.sounds[name].start()
                piece["som"][name] = {"arquivo": file, "inicio": self.sounds[name].begin}
        self.mouse = self.new_mouse(self.folder / piece["mouse"])
        if self.mouse is not None:
            self.mouse.start()
        self.data["trechos"].append(piece)
        # A captura de janela do Windows às vezes demora a acordar; recomeçar é mais rápido do que esperar.
        tries, deadline = (4, 3) if self.source.kind == "janela" else (1, 12)
        slow = self.source.kind == "janela"  # a janela pode só ter demorado: tenta a placa mais uma vez
        while True:
            if self.asleep():  # minimizado, o Windows não entrega imagem nenhuma
                user32.ShowWindow(self.source.hwnd, 9)
                time.sleep(0.4)
            offset = _clock_offset()
            command = self.command(piece)
            self.process = _start(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            seen, log = queue.Queue(), deque(maxlen=30)
            Thread(target=self.listen, args=(self.process.stderr, seen, log, piece, offset), daemon=True).start()
            Thread(target=self.count, args=(self.process.stdout,), daemon=True).start()
            try:
                moment = seen.get(timeout=deadline)
            except queue.Empty:
                moment = None
            if moment is not None:
                break
            self.process.kill()
            self.process.wait(5)
            (self.folder / "erro.txt").write_text("\n".join(log), encoding="utf-8")
            if slow and "h264_mf" in command:
                slow = False
                continue
            if not self.plain and "h264_mf" in command:
                self.plain = True  # a placa não deu conta: tenta de novo com o processador
                continue
            tries -= 1
            if tries > 0:
                continue
            if self.source.kind == "janela":
                raise FocoError("Esse programa não deixa gravar só ele. Escolha Tela inteira.")
            if self.spare:
                raise FocoError("Não consegui gravar a tela. Feche os jogos abertos e tente de novo.")
            self.spare = True
        piece["inicio"] = moment + offset
        _save(self.folder, self.data)
        self.begin = piece["inicio"]
        self.state = "gravando"

    def listen(self, pipe, seen: queue.Queue, log: deque, piece: dict, offset: float) -> None:
        clock_, moments = None, []
        for raw in pipe:
            line = raw.decode("utf-8", "replace").strip()
            match = re.match(r"\[Eval[^\]]*\] (-?\d+)\.", line)
            if match and clock_ is None:
                clock_ = int(match[1])
            elif match:
                # Cada imagem chega aqui com algum atraso; a mais rápida é a que diz melhor quando tudo começou.
                moments.append((clock_ - int(match[1])) / 1e6)
                clock_ = None
                if len(moments) == 1:
                    seen.put(moments[0])
                elif len(moments) == STAMPS:
                    piece["inicio"] = min(moments) + offset
                    _save(self.folder, self.data)
            elif line:
                log.append(line)
        seen.put(None)

    def count(self, pipe) -> None:
        for raw in pipe:
            key, _, value = raw.decode("ascii", "replace").strip().partition("=")
            if key in ("frame", "drop_frames", "dup_frames") and value.isdigit():
                self.stats[key] = int(value)

    def stop_keys(self) -> None:
        if self.keys is not None:  # com o arquivo aberto a pasta não poderia ser apagada
            self.keys.stop()

    def close(self) -> None:
        """Fecha o trecho atual. Pode ser chamado de novo sem efeito."""
        process, self.process = self.process, None
        if process is not None:
            end = qpc()
            if process.poll() is None:
                try:
                    process.stdin.write(b"q")
                    process.stdin.flush()
                    # Às vezes a captura de janela do Windows trava ao fechar; o que falta é menos de um bloco.
                    process.wait(1.5)
                except (OSError, subprocess.TimeoutExpired):
                    process.kill()
                    process.wait(5)
            if self.begin:
                self.data["trechos"][-1]["fim"] = end
                self.total += max(0.0, end - self.begin)
                self.begin = 0.0
        if self.camera is not None:
            self.camera.stop()
            entry = self.data["trechos"][-1].get("camera") if self.data["trechos"] else None
            if entry is not None and self.camera.begin:
                entry["inicio"] = self.camera.begin
            self.camera = None
        if self.mouse is not None:
            self.mouse.stop()
            self.mouse = None
        for name, sound in self.sounds.items():
            sound.stop()
            entry = self.data["trechos"][-1]["som"].get(name)
            if entry is not None:
                entry.update(ajuste=round(sound.worst, 4), buracos=sound.gaps, erro=sound.error)
        self.sounds = {}
        _save(self.folder, self.data)


# ---------- finalização ----------
@dataclass
class _Piece:
    video: Path
    seconds: float
    begin: float
    sounds: dict
    mouse: Path
    size: tuple[int, int]
    smooth: bool  # sem buracos: pode ser copiado sem codificar de novo
    camera: tuple[Path, float, float] | None = None  # arquivo, início (qpc) e duração


def _camera(root: Path, folder: Path, entry: dict | None) -> tuple[Path, float, float] | None:
    path = folder / entry["arquivo"] if entry else None
    if path is None or not path.is_file():
        return None
    try:
        lines = _call([_tool(root, "ffprobe"), "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time", "-of",
                       "csv=p=0", path], timeout=300).decode("ascii", "replace").split()
        return path, entry["inicio"], max(float(line.strip(",")) for line in lines)
    except (FocoError, ValueError):
        return None  # a câmera caiu antes da primeira imagem


def _pieces(root: Path, folder: Path, data: dict) -> list[_Piece]:
    fps, found = data["ajustes"]["fps"], []
    for item in data["trechos"]:
        video = folder / item["video"]
        if not video.is_file() or "inicio" not in item:
            continue
        try:
            facts = json.loads(_call([_tool(root, "ffprobe"), "-v", "error", "-select_streams", "v:0", "-show_entries",
                                      "packet=pts_time:stream=width,height", "-of", "json", video], timeout=300))
            size = facts["streams"][0]["width"], facts["streams"][0]["height"]
        except (FocoError, IndexError, KeyError, ValueError):
            continue  # trecho que nem chegou a ter imagem
        times = np.array([float(packet["pts_time"]) for packet in facts.get("packets", []) if "pts_time" in packet])
        if len(times) < 2:
            continue
        seconds = float(times.max()) + 1 / fps
        smooth = float(np.diff(np.sort(times)).max()) <= 0.1
        real = item.get("fim", 0) - item["inicio"]
        if 0 < real < seconds:  # o FFmpeg demora um instante para obedecer: sai o que passou do botão
            seconds = min(seconds, math.ceil(real * fps) / fps)
        if real - seconds > (1 if item.get("ao_vivo") else 0.1):  # janela parada: a última imagem vale até a hora em que parou
            seconds, smooth = real, False
        found.append(_Piece(video, seconds, item["inicio"], item["som"], folder / item["mouse"], size, smooth,
                            _camera(root, folder, item.get("camera"))))
    if not found:
        raise FocoError("Essa gravação parou antes de começar. Não tem vídeo para salvar.")
    return found


def _mix(folder: Path, pieces: list[_Piece], alone: bool = False) -> tuple[Path | None, dict[str, float], float]:
    """Junta os sons de todos os trechos, cada um no seu tempo. Devolve o volume (pico) de cada fonte.

    ``alone``: guarda também cada fonte sozinha, em ``som_<fonte>.pcm``."""
    names = sorted({name for piece in pieces for name in piece.sounds})
    if not names:
        return None, {}, 0.0
    target, peaks, short = folder / "som.pcm", dict.fromkeys(names, 0.0), 0.0
    total = 0.0
    each = {name: (folder / f"som_{name}.pcm").open("wb") for name in names} if alone else {}
    with target.open("wb") as out:
        for piece in pieces:
            # Arredonda pelo total, para a sobra de cada trecho não se acumular.
            frames = round((total + piece.seconds) * RATE) - round(total * RATE)
            total += piece.seconds
            tracks = []
            for name, entry in piece.sounds.items():
                path = folder / entry["arquivo"]
                size = path.stat().st_size // 4 if path.is_file() else 0
                data = np.memmap(path, np.int16, "r", shape=(size, 2)) if size else np.zeros((0, 2), np.int16)
                shift = round((piece.begin - entry["inicio"]) * RATE)
                tracks.append((name, data, shift))
                short = max(short, (frames + shift - size) / RATE)
            for start in range(0, frames, RATE):
                count = min(RATE, frames - start)
                block = np.zeros((count, 2), np.float32)
                single = {name: np.zeros((count, 2), np.int16) for name in each}
                for name, data, shift in tracks:
                    first, last = start + shift, start + shift + count
                    part = np.asarray(data[max(0, first):max(0, last)], np.float32)
                    if len(part):
                        peaks[name] = max(peaks[name], float(np.abs(part).max()) / 32768)
                        lead = max(0, -first)
                        block[lead:lead + len(part)] += part
                        if each:
                            single[name][lead:lead + len(part)] = part
                for name, file in each.items():
                    file.write(single[name].tobytes())
                high = np.abs(block)
                loud = high > 24000  # só o excesso é amaciado, para microfone e sistema juntos não estourarem
                if loud.any():
                    block[loud] = np.sign(block[loud]) * (24000 + 8700 * np.tanh((high[loud] - 24000) / 8700))
                out.write(block.round().astype(np.int16).tobytes())
    for file in each.values():
        file.close()
    return target, peaks, short


def _ease(value):
    value = np.clip(value, 0, 1)
    return value * value * (3 - 2 * value)


def camera(times: np.ndarray, xs: np.ndarray, ys: np.ndarray, clicks: list[tuple[float, float, float]], seconds: float,
           fps: int, mode: str, power_of: float = 1.0) -> np.ndarray:
    """Para cada imagem: aproximação e centro (fração da imagem)."""
    frames = round(seconds * fps)
    moments = np.arange(frames) / fps
    result = np.tile(np.array([1.0, 0.5, 0.5]), (frames, 1))
    if not frames or mode == "nao" or not len(times):
        return result
    ramp = 0.55
    if mode == "mouse":
        spans = [(0.0, seconds + 10, 1.5)]
    else:
        spans = []
        for when, _x, _y in clicks:
            if spans and when - 0.9 < spans[-1][1]:  # cliques próximos: não sai e entra de novo
                spans[-1] = (spans[-1][0], when + 2.4, 1.8)
            else:
                spans.append((when - 0.35, when + 2.4, 1.8))
    zoom = np.ones(frames)
    for first, last, power in spans:
        rise = _ease((moments - first) / ramp) * (1 - _ease((moments - last + ramp) / ramp))
        zoom = np.maximum(zoom, 1 + (power - 1) * power_of * rise)
    mx, my = np.interp(moments, times, xs), np.interp(moments, times, ys)
    starts = {max(0, math.floor(first * fps)): None for first, _last, _power in spans}
    for first, _last, _power in spans:
        target = next(((x, y) for when, x, y in clicks if when >= first), None)
        starts[max(0, math.floor(first * fps))] = target
    cx, cy, gx, gy = 0.5, 0.5, 0.5, 0.5
    follow = 1 - math.exp(-1 / (fps * 0.22))
    for index in range(frames):
        if index in starts:  # entrada: já nasce olhando para o clique
            cx, cy = gx, gy = starts[index] or (mx[index], my[index])
        half = 0.5 / zoom[index]
        free = half * 0.45  # o mouse passeia um pouco sem a imagem mexer
        gx = min(max(gx, mx[index] - free), mx[index] + free)
        gy = min(max(gy, my[index] - free), my[index] + free)
        cx += (gx - cx) * follow
        cy += (gy - cy) * follow
        result[index] = zoom[index], min(max(cx, half), 1 - half), min(max(cy, half), 1 - half)
    return result


def _mouse(piece: _Piece) -> tuple[np.ndarray, np.ndarray, np.ndarray, list[tuple[float, float, float]]]:
    rows = []
    if piece.mouse.is_file():
        for line in piece.mouse.read_text("ascii", "replace").splitlines():
            parts = line.split()
            if len(parts) == 4:
                try:
                    rows.append((float(parts[0]) - piece.begin, float(parts[1]), float(parts[2]), int(parts[3])))
                except ValueError:
                    pass
    clicks, before = [], 0
    for when, x, y, down in rows:
        if down & ~before and 0 <= x <= 1 and 0 <= y <= 1 and 0 <= when <= piece.seconds:
            clicks.append((when, x, y))
        before = down
    table = np.array([row[:3] for row in rows]) if rows else np.zeros((0, 3))
    return table[:, 0], np.clip(table[:, 1], 0, 1), np.clip(table[:, 2], 0, 1), clicks


RED = 97, 105, 219  # vermelho do app em YUV bt709


def _frame(raw: bytes, width: int, height: int, view, rings, ink=RED, bigger: float = 1.0) -> bytes:
    """Aproxima e desenha os cliques direto em YUV, sem converter cor."""
    luma, half = width * height, (width // 2, height // 2)
    planes = [Image.frombuffer("L", (width, height), raw, "raw", "L", 0, 1),
              Image.frombuffer("L", half, raw[luma:luma + luma // 4], "raw", "L", 0, 1),
              Image.frombuffer("L", half, raw[luma + luma // 4:], "raw", "L", 0, 1)]
    zoom, cx, cy = view
    left, top = (cx - 0.5 / zoom), (cy - 0.5 / zoom)
    if zoom > 1.001:
        for index, plane in enumerate(planes):
            wide, high = plane.size
            box = (max(0, left * wide), max(0, top * high), min(wide, (left + 1 / zoom) * wide), min(high, (top + 1 / zoom) * high))
            planes[index] = plane.resize(plane.size, Image.BILINEAR if index else Image.BICUBIC, box=box)
    elif not rings:
        return raw
    if rings:
        arrays = [np.array(plane) for plane in planes]
        size = max(18.0, min(width, height) * 0.045) * math.sqrt(zoom) * bigger
        for age, x, y in rings:
            px, py = (x - left) * zoom * width, (y - top) * zoom * height
            for index, array in enumerate(arrays):
                part = 2 if index else 1
                radius, line = size * (0.35 + 0.65 * _ease(age)) / part, max(1.0, size * 0.13 / part)
                ax, ay, reach = px / part, py / part, int(radius + line + 2)
                x0, x1 = max(0, int(ax) - reach), min(array.shape[1], int(ax) + reach + 1)
                y0, y1 = max(0, int(ay) - reach), min(array.shape[0], int(ay) + reach + 1)
                if x0 >= x1 or y0 >= y1:
                    continue
                away = np.hypot(np.arange(x0, x1) - ax, np.arange(y0, y1)[:, None] - ay)
                mask = np.clip(line / 2 + 0.7 - np.abs(away - radius), 0, 1) * 0.95 + np.clip(radius - away, 0, 1) * 0.28
                mask = np.clip(mask, 0, 1) * (1 - _ease((age - 0.45) / 0.55))
                patch = array[y0:y1, x0:x1]
                array[y0:y1, x0:x1] = (patch + (ink[index] - patch.astype(np.float32)) * mask).round()
        return b"".join(array.tobytes() for array in arrays)
    return b"".join(plane.tobytes() for plane in planes)


RING = 0.5  # segundos que o destaque do clique dura


def _compose(raw: bytes, width: int, height: int, view, rings, under, over, ink=RED, bigger: float = 1.0) -> bytes:
    """Desenhos (o zoom aproxima junto), zoom e cliques, e por cima a câmera e as teclas."""
    from foco_marcas import blend
    return blend(_frame(blend(raw, width, height, under), width, height, view, rings, ink, bigger), width, height, over)


def _render(root: Path, pieces: list[_Piece], options: Options, tail: list[str], report, layers=None) -> None:
    """Refaz a imagem com aproximação, destaque dos cliques e quadros por segundo certos."""
    from foco_marcas import yuv
    width, height = pieces[0].size
    ink = yuv(options.click_color)
    fps, total = options.fps, 0.0
    counts = []
    for piece in pieces:
        counts.append(round((total + piece.seconds) * fps) - round(total * fps))
        total += piece.seconds
    writer = _start([_tool(root), "-hide_banner", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "yuv420p", "-s",
                     f"{width}x{height}", "-r", fps, "-color_range", "tv", "-colorspace", "bt709", "-i", "pipe:0", *tail],
                    stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    errors: list[bytes] = []
    drain = Thread(target=lambda: errors.append(writer.stderr.read()), daemon=True)
    drain.start()
    bulk, made, everything = width * height * 3 // 2, 0, max(1, sum(counts))
    fit = (f"scale={width}:{height}:force_original_aspect_ratio=decrease:out_color_matrix=bt709:out_range=tv,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,"
           if any(piece.size != pieces[0].size for piece in pieces) else "")
    reader = None
    try:
        with ThreadPoolExecutor(max(2, min(6, (os.cpu_count() or 4) // 2))) as pool:
            for piece, amount in zip(pieces, counts):
                times, xs, ys, clicks = _mouse(piece)
                views = camera(times, xs, ys, clicks, amount / fps, fps, options.zoom, options.zoom_power)
                reader = _start([_tool(root), "-hide_banner", "-loglevel", "error", "-nostdin", "-i", piece.video, "-an", "-vf",
                                 f"{fit}scale=out_color_matrix=bt709:out_range=tv,fps={fps}:start_time=0,tpad=stop_mode=clone:stop=-1", "-frames:v", max(1, amount),
                                 "-f", "rawvideo", "-pix_fmt", "yuv420p", "pipe:1"],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=bulk)
                waiting = deque()
                if layers is not None:
                    layers.open(piece, amount)
                for index in range(amount):
                    raw = reader.stdout.read(bulk)
                    if len(raw) < bulk:
                        raise FocoError("Não consegui abrir um pedaço da gravação. Tente de novo.")
                    now = index / fps
                    rings = [((now - when) / RING, x, y) for when, x, y in clicks if 0 <= now - when < RING] if options.clicks else []
                    if layers is None:
                        waiting.append(pool.submit(_frame, raw, width, height, views[index], rings, ink, options.click_size))
                    else:
                        waiting.append(pool.submit(_compose, raw, width, height, views[index], rings, *layers.frame(piece.begin + now), ink, options.click_size))
                    if len(waiting) >= 12:
                        writer.stdin.write(waiting.popleft().result())
                        made += 1
                        if made % 15 == 0:
                            report(made / everything)
                while waiting:
                    writer.stdin.write(waiting.popleft().result())
                    made += 1
                reader.kill()
                reader.wait(5)
        writer.stdin.close()
        writer.wait(600)
    except OSError:
        pass  # o codificador parou; o motivo sai abaixo
    finally:
        if layers is not None:
            layers.close()
        for process in (reader, writer):
            if process is not None and process.poll() is None:
                process.kill()
                process.wait(5)
    drain.join(2)
    if writer.returncode:
        raise FocoError("Não consegui salvar o vídeo. Veja se o computador tem espaço livre e tente de novo.") from RuntimeError(
            b"".join(errors).decode("utf-8", "replace")[-800:])


def finish(root: Path, folder: Path, report=lambda part, text: None, *, target: Path | None = None) -> Result:
    """Monta o MP4 e confere. A pasta da gravação só é apagada depois que o arquivo está salvo."""
    root, folder = Path(root), Path(folder)
    try:
        data = json.loads((folder / "sessao.json").read_text(encoding="utf-8"))
        options = Options(**data["ajustes"])
        name = data["nome"]
    except (OSError, ValueError, KeyError, TypeError):
        raise FocoError("Essa gravação estragou e não dá para salvar.") from None
    report(0.0, "Juntando a imagem e o som…")
    pieces = _pieces(root, folder, data)
    seconds = sum(piece.seconds for piece in pieces)
    split = options.split and {"sistema", "mic"} <= {name for piece in pieces for name in piece.sounds}
    sound, peaks, short = _mix(folder, pieces, split)
    where = Path(target) if target else place()
    where.mkdir(parents=True, exist_ok=True)
    need = sum(piece.video.stat().st_size for piece in pieces)
    if shutil.disk_usage(where).free < need * 1.3 + (200 << 20):
        raise FocoError("Falta espaço para salvar o vídeo. Apague algumas coisas e tente de novo. A gravação está guardada.")
    partial = where / f"{name}.mp4.parcial"
    audio = ["-f", "s16le", "-ar", RATE, "-ac", 2, "-i", sound] if sound else []
    voice = ["-map", "1:a:0", "-c:a", "aac", "-b:a", "192k"] if sound else []
    if split:
        import foco_mistura
        for alone in ("sistema", "mic"):
            audio += ["-f", "s16le", "-ar", RATE, "-ac", 2, "-i", folder / f"som_{alone}.pcm"]
        voice = ["-map", "1:a:0", "-map", "2:a:0", "-map", "3:a:0", *foco_mistura.AAC, *foco_mistura.labels()]
    ending = [*voice, "-t", f"{seconds:.3f}", "-map_metadata", "-1", "-movflags", "+faststart", "-f", "mp4", "-y", partial]
    box = SIZES[options.size]
    width, height = pieces[0].size
    if box and height > width:
        box = box[::-1]
    resized = bool(box) and (width, height) != box
    same = len({piece.size for piece in pieces}) == 1
    layers = None
    if options.camera or options.keys or (folder / "desenhos.txt").is_file():
        from foco_marcas import Layers
        if Layers.needed(folder, options):
            layers = Layers(root, folder, options, pieces[0].size)
    try:
        if layers is None and options.zoom == "nao" and not options.clicks and not resized and same and all(piece.smooth for piece in pieces):
            listing = folder / "trechos.txt"
            listing.write_text("ffconcat version 1.0\n" + "".join(
                f"file '{piece.video.name}'\nduration {piece.seconds:.6f}\noutpoint {piece.seconds - 0.004:.6f}\n" for piece in pieces), encoding="utf-8")
            report(0.3, "Salvando o vídeo…")
            _call([_tool(root), "-v", "error", "-nostdin", "-f", "concat", "-i", listing, *audio, "-map", "0:v:0", "-c:v", "copy",
                   "-video_track_timescale", options.fps * 512, *ending], timeout=3600)
        else:
            name_ = encoder(root)
            scale = ["-vf", f"scale={box[0]}:{box[1]}:force_original_aspect_ratio=decrease:force_divisible_by=2:flags=lanczos,"
                     "setsar=1"] if resized else []
            text = "Colocando o zoom e os cliques…" if options.zoom != "nao" or options.clicks else "Salvando o vídeo…"
            if layers is not None:
                text = "Montando o vídeo…"
            _render(root, pieces, options, [*audio, "-map", "0:v:0", *scale, *_codec(name_, 1, options.quality), *_COLOUR,
                                            "-g", options.fps * 2, *ending], lambda part: report(0.05 + 0.9 * part, text), layers)
        report(0.97, "Conferindo se ficou certo…")
        checks = verify(root, partial, seconds, options, peaks, short, data)
        if options.camera:
            missing = sum(piece.seconds if piece.camera is None else
                          max(0.0, piece.begin + piece.seconds - piece.camera[1] - piece.camera[2]) for piece in pieces)
            checks.append(Check(missing < 1, "Sua câmera apareceu o tempo todo." if missing < 1 else
                                "Sua câmera não apareceu no vídeo." if missing > seconds - 1 else "Sua câmera não apareceu em uma parte do vídeo."))
        final = where / f"{name}.mp4"
        if final.exists():  # recuperação interrompida logo depois de salvar
            final = where / f"{name} (2).mp4"
        os.rename(partial, final)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    shutil.rmtree(folder, ignore_errors=True)
    report(1.0, "Pronto")
    return Result(final, seconds, checks)


def verify(root: Path, path: Path, seconds: float, options: Options, peaks: dict[str, float], short: float,
           data: dict) -> list[Check]:
    facts = json.loads(_call([_tool(root, "ffprobe"), "-v", "error", "-show_streams", "-of", "json", path], timeout=60))
    tracks = {stream["codec_type"]: stream for stream in reversed(facts["streams"])}  # de cada tipo, vale o primeiro
    checks = []
    video = tracks.get("video")
    long = float(video.get("duration", 0)) if video else 0.0
    checks.append(Check(abs(long - seconds) < 0.25, f"O vídeo tem {clock(long)}." if abs(long - seconds) < 0.25 else
                        f"O vídeo ficou com {clock(long)}, mas você gravou {clock(seconds)}. Veja se falta algum pedaço."))
    dark = True
    for part in (0.05, 0.3, 0.55, 0.8, 0.95):
        raw = _call([_tool(root), "-v", "error", "-nostdin", "-ss", f"{long * part:.3f}", "-f", "mp4", "-i", path, "-frames:v", 1,
                     "-vf", "scale=96:54", "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1"], timeout=60)
        small = np.frombuffer(raw, np.uint8)
        if small.size and (small.max() > 32 or np.ptp(small) > 8):
            dark = False
            break
    checks.append(Check(not dark, "A imagem ficou toda preta. Alguns filmes e programas não deixam gravar."
                        if dark else "A imagem foi gravada."))
    for name, on, text in (("sistema", options.system, "O som do computador"), ("mic", options.mic, "Sua voz")):
        if not on:
            continue
        peak = peaks.get(name, 0.0)
        failed = any(piece["som"].get(name, {}).get("erro") for piece in data["trechos"])
        if name not in peaks or (failed and peak == 0):
            checks.append(Check(False, f"{text} não foi gravado. Veja se o fone ou a caixa de som está ligado." if name == "sistema" else
                                "Sua voz não foi gravada. Ligue o microfone e grave de novo."))
        elif peak < 0.0015:
            # Computador calado é normal; microfone calado quase nunca é.
            checks.append(Check(name == "sistema", "Nada tocou no computador enquanto gravava." if name == "sistema" else
                                "Não ouvi a sua voz. Veja se o microfone está ligado e grave de novo."))
        elif name == "mic" and peak < 0.02:
            checks.append(Check(False, "Sua voz ficou muito baixa. Fale mais perto do microfone."))
        else:
            checks.append(Check(True, f"{text} foi gravado certinho." if name == "sistema" else "Som da sua voz gravado certinho."))
    if options.system or options.mic:
        voice = tracks.get("audio")
        gap = abs(float(voice.get("duration", 0)) - long) + abs(float(voice.get("start_time", 0)) - float(video.get("start_time", 0))) if voice else 9
        good = gap < 0.12 and short < 0.3
        checks.append(Check(good, "O som está junto com a imagem." if good else "O som pode estar adiantado ou atrasado. Assista para conferir."))
    return checks


def thumbnail(root: Path, path: Path, position: float) -> Image.Image | None:
    """Uma imagem do vídeo pronto, para mostrar no fim."""
    try:
        raw = _call([_tool(root), "-v", "error", "-nostdin", "-ss", f"{position:.2f}", "-i", path, "-frames:v", 1, "-vf",
                     "scale=720:720:force_original_aspect_ratio=decrease", "-c:v", "png", "-f", "image2pipe", "pipe:1"], timeout=30)
        return Image.open(io.BytesIO(raw)).convert("RGBA")
    except (FocoError, OSError, subprocess.SubprocessError):
        return None


def clock(seconds: float) -> str:
    seconds = int(seconds)
    hours, rest = divmod(seconds, 3600)
    return (f"{hours}:" if hours else "") + f"{rest // 60:02}:{rest % 60:02}"


def unfinished(root: Path, *, skip: Path | None = None) -> list[tuple[Path, float]]:
    """Gravações que não chegaram a virar MP4, com a hora em que começaram."""
    found = []
    for folder in (Path(root) / "Temp").glob(PREFIX + "*"):
        if folder.is_dir() and folder != skip:
            if any(folder.glob("[0-9][0-9][0-9].mkv")) and (folder / "sessao.json").is_file():
                found.append((folder, folder.stat().st_ctime))
            else:
                shutil.rmtree(folder, ignore_errors=True)
    return sorted(found, key=lambda item: item[1])


def discard(root: Path, folder: Path) -> None:
    folder = Path(folder)
    if folder.parent == Path(root) / "Temp" and folder.name.startswith(PREFIX):
        shutil.rmtree(folder, ignore_errors=True)
