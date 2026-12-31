"""O que entra por cima do vídeo no final: câmera, desenhos feitos na tela e teclas.

Enquanto grava, só se anota em texto o que aconteceu e quando. Quem não usa nada disso não gasta nada: os
arquivos nem são criados e o vídeo sai pelo mesmo caminho de sempre.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import subprocess
from threading import Event, Thread

import numpy as np
from PIL import Image, ImageDraw, ImageFont

import foco_gravar as motor

WIDTHS = {"caneta": 0.007, "marca": 0.032, "seta": 0.008, "quadro": 0.007}  # espessura, em parte do lado menor
MARKER = 0.42  # força do marca-texto
WHITE = 235, 128, 128


# ---------- pedaços colados na imagem ----------
@dataclass
class Patch:
    """Um pedaço para misturar na imagem em YUV. Posição e medidas sempre pares."""
    x: int
    y: int
    mask: np.ndarray  # uint8, altura × largura
    small: np.ndarray  # a mesma máscara na metade do tamanho
    color: tuple  # três números, ou três imagens do tamanho do pedaço
    alpha: float = 1.0


def halve(mask: np.ndarray) -> np.ndarray:
    high, wide = mask.shape
    return mask.reshape(high // 2, 2, wide // 2, 2).mean((1, 3)).astype(np.uint8)


def blend(raw: bytes, width: int, height: int, patches) -> bytes:
    if not patches:
        return raw
    data = np.frombuffer(raw, np.uint8).copy()
    luma, half = width * height, (height // 2, width // 2)
    planes = (data[:luma].reshape(height, width), data[luma:luma + luma // 4].reshape(half), data[luma + luma // 4:].reshape(half))
    for patch in patches:
        for index, plane in enumerate(planes):
            part, mask = (2, patch.small) if index else (1, patch.mask)
            x, y = patch.x // part, patch.y // part
            spot = plane[y:y + mask.shape[0], x:x + mask.shape[1]]
            power = mask.astype(np.float32) * (patch.alpha / 255)
            spot[:] = (spot + (patch.color[index] - spot.astype(np.float32)) * power + 0.5).astype(np.uint8)
    return data.tobytes()


def yuv(color: str) -> tuple[float, float, float]:
    """Cor #rrggbb em YUV bt709 de vídeo."""
    red, green, blue = (int(color[place:place + 2], 16) / 255 for place in (1, 3, 5))
    light = 0.2126 * red + 0.7152 * green + 0.0722 * blue
    return 16 + 219 * light, 128 + 224 * (blue - light) / 1.8556, 128 + 224 * (red - light) / 1.5748


# ---------- desenhos ----------
class Notes:
    """Escreve os desenhos assim que acontecem; numa queda eles continuam lá."""

    def __init__(self, path: Path):
        self.path, self.out, self.next = path, None, 0

    def write(self, *event) -> None:
        if self.out is None:
            self.out = self.path.open("a", encoding="ascii", buffering=1)
        self.out.write(json.dumps([round(motor.qpc(), 4), *event]) + "\n")

    def begin(self, kind: str, color: str, x: float, y: float) -> int:
        self.next += 1
        self.write("novo", self.next, kind, color, round(x, 5), round(y, 5))
        return self.next

    def move(self, number: int, x: float, y: float) -> None:
        self.write("ponto", number, round(x, 5), round(y, 5))

    def erase(self, number: int) -> None:
        self.write("some", number)

    def clear(self) -> None:
        if self.out is not None:
            self.write("limpar")

    def close(self) -> None:
        if self.out is not None:
            self.out.close()
            self.out = None


def head(x0: float, y0: float, x1: float, y1: float, size: float) -> list[tuple[float, float]]:
    """As duas pontas da seta."""
    angle = math.atan2(y1 - y0, x1 - x0)
    return [(x1 - size * math.cos(angle + turn), y1 - size * math.sin(angle + turn)) for turn in (0.5, -0.5)]


class Stroke:
    def __init__(self, born: float, kind: str, color: str, x: float, y: float):
        self.born, self.died, self.kind, self.color = born, math.inf, kind, color
        self.times, self.points = [born], [(x, y)]
        self.shown, self.patch, self.big = 0, None, None

    def at(self, now: float, width: int, height: int) -> Patch | None:
        """O desenho como estava neste instante. Os instantes são pedidos em ordem."""
        count = int(np.searchsorted(self.times, now, "right"))
        if count != self.shown:
            self.paint(count, width, height)
            self.shown = count
        return self.patch

    def paint(self, count: int, width: int, height: int) -> None:
        line = max(2.0, WIDTHS[self.kind] * min(width, height))
        spots = [(x * width, y * height) for x, y in self.points]
        long = self.kind in ("caneta", "marca")
        if not long:
            spots = [spots[0], spots[count - 1]]
        reach = line * (5 if self.kind == "seta" else 1) + 4
        if self.big is None or not long:
            left, top = (int(min(axis) - reach) // 2 * 2 for axis in zip(*spots))
            right, low = (int(max(axis) + reach) // 2 * 2 + 2 for axis in zip(*spots))
            left, top, right, low = max(0, left), max(0, top), min(width, right), min(height, low)
            if right - left < 2 or low - top < 2:
                self.patch = None
                return
            self.box = left, top, right, low
            self.big = Image.new("L", (2 * (right - left), 2 * (low - top)))  # o dobro, para a borda sair lisa
            self.mask = np.zeros((low - top, right - left), np.uint8)
            self.small = np.zeros((self.mask.shape[0] // 2, self.mask.shape[1] // 2), np.uint8)
            self.shown = 0
        left, top, right, low = self.box
        spots = [(2 * (x - left), 2 * (y - top)) for x, y in spots]
        pen, wide = ImageDraw.Draw(self.big), 2 * line
        if long:
            parts = [spots[max(0, self.shown - 1):count]]  # só o que é novo
        elif self.kind == "seta":
            size = min(4.5 * wide, 0.6 * math.dist(*spots))
            parts = [spots] + [[spots[1], tip] for tip in head(*spots[0], *spots[1], size)]
        else:
            (x0, y0), (x1, y1) = spots
            parts = [[(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]]
        touched = []
        for part in parts:
            if len(part) > 1:
                pen.line(part, fill=255, width=round(wide), joint="curve")
            for x, y in part:
                pen.ellipse((x - wide / 2, y - wide / 2, x + wide / 2, y + wide / 2), fill=255)
            touched += part
        # Só o pedaço mexido é reduzido de novo.
        x0, y0 = (max(0, int((min(axis) - wide) / 4) * 2) for axis in zip(*touched))
        x1, y1 = min(right - left, int((max(x for x, _y in touched) + wide) / 4) * 2 + 2), min(low - top, int((max(y for _x, y in touched) + wide) / 4) * 2 + 2)
        self.mask, self.small = self.mask.copy(), self.small.copy()  # a cópia antiga pode estar em uso por outra imagem
        if x1 > x0 and y1 > y0:
            self.mask[y0:y1, x0:x1] = np.asarray(self.big.crop((2 * x0, 2 * y0, 2 * x1, 2 * y1)).reduce(2))
            self.small[y0 // 2:y1 // 2, x0 // 2:x1 // 2] = halve(self.mask[y0:y1, x0:x1])
        self.patch = Patch(left, top, self.mask, self.small, yuv(self.color), MARKER if self.kind == "marca" else 1.0)


def _lines(path: Path) -> list[list]:
    found = []
    if path.is_file():
        for line in path.read_text("utf-8", "replace").splitlines():
            try:
                found.append(json.loads(line))
            except ValueError:
                pass  # última linha cortada por uma queda
    return found


def strokes(path: Path) -> list[Stroke]:
    found: dict[int, Stroke] = {}
    for event in _lines(path):
        try:
            when, what = event[:2]
            if what == "novo":
                found[event[2]] = Stroke(when, *event[3:7])
            elif what == "ponto":
                found[event[2]].times.append(when)
                found[event[2]].points.append((event[3], event[4]))
            else:
                for number, stroke in found.items():
                    if what == "limpar" or number == event[2]:
                        stroke.died = min(stroke.died, when)
        except (KeyError, IndexError, TypeError, ValueError):
            pass
    return [stroke for stroke in found.values() if stroke.kind in WIDTHS]


# ---------- teclas ----------
SPECIAL = {0x0D: "Enter", 0x1B: "Esc", 0x09: "Tab", 0x2D: "Insert", 0x2E: "Delete", 0x24: "Home", 0x23: "End", 0x21: "Page Up",
           0x22: "Page Down", 0x25: "←", 0x26: "↑", 0x27: "→", 0x28: "↓", 0x2C: "Print Screen",
           **{0x6F + number: f"F{number}" for number in range(1, 13)}}
WITH = {**{code: chr(code) for code in (*range(0x30, 0x3A), *range(0x41, 0x5B))}, 0x20: "Espaço", 0xBB: "+", 0xBD: "-"}


class Keys(Thread):
    """Anota só atalhos (Ctrl+C) e teclas especiais (Enter, F5). O que a pessoa digita nunca é lido nem guardado.

    As letras só são consultadas com Ctrl, Alt ou Windows apertado. Uma letra que já estava apertada antes não conta,
    e Ctrl+Alt (o mesmo que AltGr, que escreve símbolos) também não.
    """

    def __init__(self, path: Path, *, pressed=None):
        super().__init__(daemon=True)
        self.path, self.done = path, Event()
        self.pressed = pressed or (lambda code: bool(motor.user32.GetAsyncKeyState(code) & 0x8000))
        self.held: set[int] = {code for code in SPECIAL if self.pressed(code)}
        self.letters: set[int] | None = None

    def look(self) -> list[str]:
        """Um olhar no teclado; devolve o que foi apertado agora."""
        down = self.pressed
        control, alt, shift = down(0x11), down(0x12), down(0x10)
        windows = down(0x5B) or down(0x5C)
        start = [name for on, name in ((control, "Ctrl"), (alt, "Alt"), (windows, "Windows"), (shift, "Shift")) if on]
        found = []
        now = {code for code in SPECIAL if down(code)}
        for code in sorted(now - self.held):
            if not (control and alt and code in (0x78, 0x79)):  # os atalhos do próprio Foco
                found.append(" + ".join([*start, SPECIAL[code]]))
        self.held = now
        if (control or alt or windows) and not (control and alt):
            letters = {code for code in WITH if down(code)}
            if self.letters is not None and (down(0x11), down(0x12)) == (control, alt) and (control or alt or down(0x5B) or down(0x5C)):
                found += [" + ".join([*start, WITH[code]]) for code in sorted(letters - self.letters)]
            self.letters = letters
        else:
            self.letters = None
        return found

    def run(self) -> None:
        with self.path.open("w", encoding="utf-8", buffering=1) as out:
            while not self.done.wait(0.012):
                for name in self.look():
                    if not motor.own_window(motor.user32.GetForegroundWindow()):
                        out.write(json.dumps([round(motor.qpc(), 4), name]) + "\n")

    def stop(self) -> None:
        self.done.set()
        self.join(1)


SHOW = 1.6  # segundos que uma tecla fica à vista


def key_patch(name: str, width: int, height: int) -> Patch:
    """Plaquinha escura com o nome da tecla, embaixo no meio."""
    size = max(14, round(min(width, height) * 0.05))
    font = ImageFont.truetype("segoeuib.ttf", size)
    wide = min(width // 2 * 2, int(font.getlength(name) + 1.6 * size) // 2 * 2)
    high = int(2 * size) // 2 * 2
    plate = Image.new("L", (3 * wide, 3 * high))
    ImageDraw.Draw(plate).rounded_rectangle((0, 0, 3 * wide - 1, 3 * high - 1), 3 * high * 0.28, fill=225)
    mask = np.asarray(plate.reduce(3))
    light = Image.new("L", (wide, high), 28)
    ImageDraw.Draw(light).text((wide / 2, high / 2), name, font=font, fill=235, anchor="mm")
    return Patch((width - wide) // 4 * 2, (height - high - round(height * 0.05)) // 2 * 2, mask, halve(mask),
                 (np.asarray(light, np.float32), 128, 128))


# ---------- câmera ----------
def shape_masks(side: int, shape: str) -> tuple[np.ndarray, np.ndarray]:
    """O recorte da câmera e o aro branco em volta."""
    big, line = 3 * side, max(2, round(side * 0.018)) * 3
    radius = big / 2 if shape == "bolinha" else big * 0.14

    def drawn(inset, power):
        image = Image.new("L", (big, big))
        ImageDraw.Draw(image).rounded_rectangle((inset, inset, big - 1 - inset, big - 1 - inset), max(0, radius - inset), fill=power)
        return np.asarray(image.reduce(3))

    whole = drawn(0, 255)
    return whole, whole - np.minimum(whole, drawn(line, 255))


class Layers:
    """Entrega, imagem por imagem, o que vai por baixo (acompanha o zoom) e por cima (fica parado)."""

    def __init__(self, root: Path, folder: Path, options, size: tuple[int, int]):
        self.root, self.options, (self.width, self.height) = root, options, size
        self.strokes = strokes(folder / "desenhos.txt")
        self.keys = [event for event in _lines(folder / "teclas.txt") if len(event) == 2] if options.keys else []
        self.spots = [(0.0, options.camera_x, options.camera_y)]
        self.spots += [event for event in _lines(folder / "camera.txt") if len(event) == 3]
        self.plates: dict[str, Patch] = {}
        self.reader = None
        if options.camera:
            import foco_camera
            self.place, self.side = foco_camera.place, foco_camera.place(self.width, self.height, options.camera_size, 0, 0)[2]
            self.cut, self.ring = shape_masks(self.side, options.camera_shape)
            self.halves = halve(self.cut), halve(self.ring)

    @staticmethod
    def needed(folder: Path, options) -> bool:
        return bool(options.camera or options.keys and _lines(folder / "teclas.txt") or strokes(folder / "desenhos.txt"))

    def open(self, piece, amount: int) -> None:
        self.close()
        if piece.camera is not None:
            path, begin, _seconds = piece.camera
            fps = self.options.fps
            self.reader = motor._start([motor._tool(self.root), "-hide_banner", "-loglevel", "error", "-nostdin", "-i", path, "-an", "-vf",
                                        f"scale={self.side}:{self.side}:flags=area,fps={fps}:start_time={piece.begin - begin:.4f}",
                                        "-frames:v", max(1, amount), "-f", "rawvideo", "-pix_fmt", "yuv420p", "pipe:1"],
                                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def close(self) -> None:
        if self.reader is not None:
            self.reader.kill()
            self.reader.wait(5)
            self.reader.stdout.close()
            self.reader = None

    def frame(self, now: float) -> tuple[list[Patch], list[Patch]]:
        """``now`` é a hora do Windows (qpc) desta imagem."""
        under = [patch for stroke in self.strokes if stroke.born <= now < stroke.died
                 if (patch := stroke.at(now, self.width, self.height)) is not None]
        over = []
        if self.reader is not None:
            side = self.side
            raw = self.reader.stdout.read(side * side * 3 // 2)
            if len(raw) == side * side * 3 // 2:
                data, half = np.frombuffer(raw, np.uint8).astype(np.float32), side // 2
                _when, x, y = max((spot for spot in self.spots if spot[0] <= now), key=lambda spot: spot[0])
                left, top, _side = self.place(self.width, self.height, self.options.camera_size, x, y)
                planes = (data[:side * side].reshape(side, side), data[side * side:side * side * 5 // 4].reshape(half, half),
                          data[side * side * 5 // 4:].reshape(half, half))
                over += [Patch(left, top, self.cut, self.halves[0], planes), Patch(left, top, self.ring, self.halves[1], WHITE)]
            else:
                self.close()  # a câmera foi desligada antes do fim
        recent = [event for event in self.keys if event[0] <= now < event[0] + SHOW]
        if recent:
            when, name = recent[-1]
            if name not in self.plates:
                self.plates[name] = key_patch(name, self.width, self.height)
            plate = self.plates[name]
            over.append(Patch(plate.x, plate.y, plate.mask, plate.small, plate.color, min(1.0, (when + SHOW - now) / 0.3)))
        return under, over
