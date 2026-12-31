"""Ícones e botões redondos do Foco, desenhados com PIL em tamanho grande e reduzidos, para ficarem nítidos em qualquer escala."""

from __future__ import annotations

import math
import tkinter as tk

from PIL import Image, ImageDraw

import reels_theme as theme

K = 4


class Pen:
    """Traços de ponta redonda numa grade de 24 × 24."""

    def __init__(self, image: Image.Image, left: float, top: float, side: float, color: str, line: float = 1.8):
        self.draw, self.left, self.top, self.unit = ImageDraw.Draw(image), left, top, side / 24
        self.color, self.width = color, line * side / 24

    def at(self, x, y):
        return self.left + x * self.unit, self.top + y * self.unit

    def line(self, *points, width=None):
        width = (width or self.width / self.unit) * self.unit
        spots = [self.at(*point) for point in points]
        for (x0, y0), (x1, y1) in zip(spots, spots[1:]):
            self.draw.line((x0, y0, x1, y1), fill=self.color, width=round(width))
        for x, y in spots:
            self.draw.ellipse((x - width / 2, y - width / 2, x + width / 2, y + width / 2), fill=self.color)

    def box(self, x0, y0, x1, y1, radius=2.0, fill=False):
        area = *self.at(x0, y0), *self.at(x1, y1)
        if fill:
            self.draw.rounded_rectangle(area, radius * self.unit, fill=self.color)
        else:
            self.draw.rounded_rectangle(area, radius * self.unit, outline=self.color, width=round(self.width))

    def circle(self, x, y, radius, fill=False):
        area = *self.at(x - radius, y - radius), *self.at(x + radius, y + radius)
        if fill:
            self.draw.ellipse(area, fill=self.color)
        else:
            self.draw.ellipse(area, outline=self.color, width=round(self.width))

    def arc(self, x, y, radius, start, end):
        steps = max(4, int(abs(end - start) / 8))
        self.line(*[(x + radius * math.cos(math.radians(start + (end - start) * i / steps)),
                     y + radius * math.sin(math.radians(start + (end - start) * i / steps))) for i in range(steps + 1)])

    def shape(self, *points):
        self.draw.polygon([self.at(*point) for point in points], fill=self.color)
        self.line(*points, points[0], width=1.2)


def _tela(p):
    p.box(2.5, 4, 21.5, 17)
    p.line((12, 17), (12, 20.5))
    p.line((8, 20.5), (16, 20.5))


def _janela(p):
    p.box(3, 4, 21, 20)
    p.line((3.5, 9), (20.5, 9))
    p.circle(6.4, 6.6, 0.8, True)
    p.circle(9.2, 6.6, 0.8, True)


def _area(p):
    for x, sx in ((3.5, 1), (20.5, -1)):
        for y, sy in ((4.5, 1), (19.5, -1)):
            p.line((x + 4.5 * sx, y), (x, y), (x, y + 4 * sy))
    p.line((12, 9), (12, 15))
    p.line((9, 12), (15, 12))


def _som(p):
    p.shape((3.5, 9.5), (7, 9.5), (11.5, 5.5), (11.5, 18.5), (7, 14.5), (3.5, 14.5))
    p.arc(11.5, 12, 4.5, -45, 45)
    p.arc(11.5, 12, 8.5, -45, 45)


def _mic(p):
    p.box(9, 2.8, 15, 14, 3, True)
    p.arc(12, 11, 6.5, 0, 180)
    p.line((12, 17.5), (12, 21))
    p.line((8.5, 21), (15.5, 21))


def _ajustes(p):
    p.circle(12, 12, 6.2)
    p.circle(12, 12, 2.3)
    for turn in range(8):
        c, s = math.cos(turn * math.pi / 4), math.sin(turn * math.pi / 4)
        p.line((12 + 6.8 * c, 12 + 6.8 * s), (12 + 9 * c, 12 + 9 * s), width=3)


def _sol(p):
    p.circle(12, 12, 4, True)
    for turn in range(8):
        c, s = math.cos(turn * math.pi / 4), math.sin(turn * math.pi / 4)
        p.line((12 + 7 * c, 12 + 7 * s), (12 + 9.3 * c, 12 + 9.3 * s))


def _lua(p):
    p.arc(12, 12, 8.2, 65, 295)
    end = 12 + 8.2 * math.cos(math.radians(65)), 12 + 8.2 * math.sin(math.radians(65))
    reach = math.hypot(end[0] - 19, end[1] - 12)
    turn = math.degrees(math.atan2(end[1] - 12, end[0] - 19))
    p.arc(19, 12, reach, turn, 360 - turn)


def _foto(p):
    p.box(2.5, 7, 21.5, 19.5)
    p.line((8, 7), (9.5, 4.5), (14.5, 4.5), (16, 7))
    p.circle(12, 13, 3.6)


def _pasta(p):
    p.line((3, 18.5), (3, 5.5), (9, 5.5), (11.2, 8), (21, 8), (21, 18.5), (3, 18.5))


def _voltar(p):
    p.line((11, 5.5), (4.5, 12), (11, 18.5))
    p.line((4.5, 12), (20, 12))


def _pausar(p):
    p.box(6.5, 5, 10, 19, 1.4, True)
    p.box(14, 5, 17.5, 19, 1.4, True)


def _continuar(p):
    p.shape((8, 5.5), (18.5, 12), (8, 18.5))


def _parar(p):
    p.box(6, 6, 18, 18, 2.4, True)


def _camera(p):
    p.box(1.8, 5.5, 15.8, 18.5, 2.6)
    p.shape((18, 10.8), (22, 7.8), (22, 16.2), (18, 13.2))


def _texto(p):
    p.line((4, 5.5), (20, 5.5))
    p.line((4, 10), (20, 10))
    p.line((4, 14.5), (20, 14.5))
    p.line((4, 19), (12, 19))


def _mais(p):
    p.line((5, 12), (19, 12))
    p.line((12, 5), (12, 19))


def _menos(p):
    p.line((5, 12), (19, 12))


def _caneta(p):
    p.line((4, 20), (5.2, 15.4), (16.6, 4), (20, 7.4), (8.6, 18.8), (4, 20))
    p.line((14, 6.6), (17.4, 10))


def _marca(p):
    p.line((8, 13), (15.5, 4.5), (20, 9), (11.5, 16.5), (8, 13))
    p.line((8, 13), (6.5, 17.8), (11.5, 16.5))
    p.line((4, 21), (20, 21), width=2.6)


def _seta(p):
    p.line((5, 19), (19, 5))
    p.line((10, 5), (19, 5), (19, 14))


def _quadro(p):
    p.box(3.5, 5.5, 20.5, 18.5, 1.5)


def _desfazer(p):
    p.line((8.5, 4.5), (4, 9), (8.5, 13.5))
    p.line((4, 9), (14, 9))
    p.arc(14, 14, 5, -90, 90)
    p.line((14, 19), (8, 19))


def _lixeira(p):
    p.line((4, 6.5), (20, 6.5))
    p.line((9, 6.5), (9.6, 3.5), (14.4, 3.5), (15, 6.5))
    p.line((6, 6.5), (7, 20.5), (17, 20.5), (18, 6.5))
    p.line((10.3, 10.5), (10.6, 16.5))
    p.line((13.7, 10.5), (13.4, 16.5))


def _fechar(p):
    p.line((5.5, 5.5), (18.5, 18.5))
    p.line((18.5, 5.5), (5.5, 18.5))


ICONS = {"camera": _camera, "texto": _texto, "mais": _mais, "menos": _menos, "caneta": _caneta, "marca": _marca, "seta": _seta, "quadro": _quadro, "desfazer": _desfazer,
         "lixeira": _lixeira, "fechar": _fechar, "tela": _tela, "janela": _janela, "area": _area, "som": _som, "mic": _mic, "ajustes": _ajustes, "sol": _sol, "lua": _lua,
         "foto": _foto, "pasta": _pasta, "voltar": _voltar, "pausar": _pausar, "continuar": _continuar, "parar": _parar}


def icon(widget, name: str, size: int, color: str, background: str):
    side = theme.px(widget, size)
    image = Image.new("RGBA", (side * K, side * K), background)
    ICONS[name](Pen(image, 0, 0, side * K, color))
    return theme.photo(widget, image.resize((side, side), Image.LANCZOS))


class RoundButton(tk.Label):
    """Botão redondo. ``name`` vazio é o botão de gravar: aro claro e miolo vermelho. No tipo "cor", ``name`` é a cor."""

    def __init__(self, parent, name: str, size: int, command, *, background: str, tip="", kind: str = "normal"):
        super().__init__(parent, background=background, borderwidth=0, cursor="hand2", takefocus=1)
        self.name, self.size, self.command, self.back, self.kind = name, theme.px(parent, size), command, background, kind
        self.over = self.down = self.focused = self.chosen = False
        self.enabled, self.pictures = True, {}
        for event, values in (("<Enter>", {"over": True}), ("<Leave>", {"over": False, "down": False}), ("<FocusIn>", {"focused": True}),
                              ("<FocusOut>", {"focused": False}), ("<ButtonPress-1>", {"down": True})):
            self.bind(event, lambda _event, values=values: self.set(**values))
        self.bind("<ButtonRelease-1>", self.release)
        for key in ("<Return>", "<space>"):
            self.bind(key, lambda _event: self.invoke())
        if tip:
            theme.tooltip(self, tip)
        self.set()

    def set(self, **values) -> None:
        for key, value in values.items():
            setattr(self, key, value)
        key = self.name, self.enabled, self.over and self.enabled, self.down and self.enabled, self.focused, self.chosen
        if key not in self.pictures:
            self.pictures[key] = theme.photo(self, self.paint())
        self.configure(image=self.pictures[key], cursor="hand2" if self.enabled else "arrow")

    def release(self, event) -> None:
        inside = self.down and 0 <= event.x < self.winfo_width() and 0 <= event.y < self.winfo_height()
        self.set(down=False)
        if inside:
            self.invoke()

    def invoke(self) -> None:
        if self.enabled:
            self.command()

    def paint(self) -> Image.Image:
        n = self.size * K
        image = Image.new("RGBA", (n, n), self.back)
        draw = ImageDraw.Draw(image)
        over, down = self.over and self.enabled, self.down and self.enabled
        ring = theme.RING if self.focused else None

        def disc(inset, color):
            draw.ellipse((inset, inset, n - 1 - inset, n - 1 - inset), fill=color)

        red = theme.ACCENT_PRESSED if down else theme.ACCENT_HOVER if over else theme.ACCENT
        if not self.name:
            disc(0, ring or (theme.TEXT if over else theme.EDGE))
            disc(n * 0.045, self.back)
            disc(n * (0.13 if down else 0.095 if over else 0.11), theme.ACCENT_MARK if over else theme.ACCENT)
            return image.resize((self.size, self.size), Image.LANCZOS)
        if self.kind == "cor":
            disc(0, theme.TEXT if self.chosen else ring or self.back)
            disc(n * 0.1, self.back)
            disc(n * (0.17 if over or self.chosen else 0.21), theme.EDGE)
            disc(n * (0.2 if over or self.chosen else 0.24), self.name)
            return image.resize((self.size, self.size), Image.LANCZOS)
        if self.kind == "vermelho":
            disc(0, ring or (red if self.enabled else theme.ACCENT_OFF))
            disc(n * 0.05, red if self.enabled else theme.ACCENT_OFF)
            color = theme.ON_ACCENT if self.enabled else theme.ON_ACCENT_OFF
        elif self.kind == "liso":  # só o desenho, com fundo ao passar o mouse
            disc(0, ring or (theme.HOVER if over else self.back))
            disc(n * 0.05, theme.PRESSED if down else theme.ACCENT_SOFT if self.chosen else theme.HOVER if over else self.back)
            color = theme.DISABLED if not self.enabled else theme.TEXT if over or self.chosen else theme.MUTED
        else:
            disc(0, ring or theme.BORDER)
            disc(n * 0.03 if not ring else n * 0.05, theme.PRESSED if down or not self.enabled else theme.HOVER if over else theme.RAISED)
            color = theme.TEXT if self.enabled else theme.DISABLED
        side = n * (0.6 if self.kind == "liso" else 0.46)
        ICONS[self.name](Pen(image, (n - side) / 2, (n - side) / 2, side, color))
        return image.resize((self.size, self.size), Image.LANCZOS)
