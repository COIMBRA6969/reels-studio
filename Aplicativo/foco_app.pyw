"""Foco: grava a tela. Janela, contagem, barrinha e atalhos; quem grava é ``foco_gravar.py``."""

from __future__ import annotations

import os

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")  # antes do numpy: reserva centenas de MB a menos

import ctypes
from ctypes import wintypes
from datetime import datetime
import json
from pathlib import Path
import queue
import subprocess
import shutil
import sys
import tempfile
from threading import Event, Lock, Thread
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import traceback
import winreg

from PIL import Image, ImageDraw, ImageFont

import foco_desenho as desenho
import foco_gravar as motor
import foco_programa
import reels_keys
import reels_places
import reels_prefs
import reels_theme as theme
import reels_versao

ROOT = Path(__file__).resolve().parent.parent
APP_DIR = Path(__file__).resolve().parent
SETTINGS = APP_DIR / "foco_ajustes.json"
KINDS = {"tela": "Tela inteira", "janela": "Um programa", "area": "Um pedaço"}
ZOOMS = {"nao": "Não usar", "clique": "Quando eu clicar", "mouse": "Sempre, seguindo o mouse"}
QUALITIES = {"leve": "Qualidade leve", "boa": "Qualidade boa", "maxima": "Qualidade máxima"}
RECORD_SIZES = {"original": "Tamanho da tela", "720": "HD (720)", "1080": "Full HD (1080)"}
MOTION = {30: "30 quadros", 60: "60 quadros"}
SAVE_QUALITIES = {"leve": "Leve (arquivo menor)", "boa": "Boa", "maxima": "Máxima (arquivo maior)"}
SAVE_SIZES = {"original": "Igual ao vídeo", "720": "HD (720)", "1080": "Full HD (1080)"}
GIF_SIZES = {"pequeno": "Pequeno", "medio": "Médio", "grande": "Grande"}
FORMATS = {"video": ("Vídeo", "MP4"), "som": ("Só o som", "MP3"), "gif": ("Animação", "GIF")}
LIMITS = {0: "Não", 5: "Depois de 5 minutos", 15: "Depois de 15 minutos", 30: "Depois de 30 minutos",
          60: "Depois de 1 hora", 120: "Depois de 2 horas"}
CAMERA_SIZES = {"pequena": "Pequena", "media": "Média", "grande": "Grande"}
CAMERA_SHAPES = {"bolinha": "Bolinha", "quadrado": "Quadrado"}
PACES = {100: "Devagar", 130: "Normal", 170: "Rápido"}  # palavras por minuto
LETTERS = {"pequena": "Pequena", "media": "Média", "grande": "Grande"}
COUNTS = {0: "Não esperar", 1: "1 segundo", 2: "2 segundos", 3: "3 segundos", 5: "5 segundos", 10: "10 segundos"}
DEFAULT_MIC = "Microfone principal do computador"
TIPS = {"tela": "Grava tudo o que aparece na tela", "janela": "Grava só o programa que você escolher, mesmo com outro na frente",
        "area": "Grava só a parte da tela que você marcar com o mouse"}
# nome: (número no Windows, o que faz, tecla de fábrica)
KEYS = {"gravar": (1, "Gravar e parar", "Ctrl+Alt+F9"), "pausar": (2, "Pausar e continuar", "Ctrl+Alt+F10"),
        "replay": (3, "Salvar os últimos minutos", "Ctrl+Alt+F8"), "foto": (4, "Tirar foto da tela", "Ctrl+Alt+F7"),
        "desenhar": (5, "Desenhar na tela", "Ctrl+Alt+F6")}
PARTS = {"gravar": "Gravar", "teclas": "Teclas", "minutos": "Últimos minutos", "salvar": "Salvar e cor"}
MINUTES = {15: "15 segundos", 30: "30 segundos", 60: "1 minuto", 120: "2 minutos", 180: "3 minutos", 300: "5 minutos", 600: "10 minutos",
           900: "15 minutos", 1200: "20 minutos", 1800: "30 minutos", 3600: "1 hora"}
INKS = {"#ff3b3b": "Vermelho", "#ffd43b": "Amarelo", "#37b24d": "Verde", "#4dabf7": "Azul", "#ffffff": "Branco", "#111111": "Preto"}
SPACES = {0: "Não avisar", 5: "5 GB", 10: "10 GB", 20: "20 GB", 50: "50 GB", 100: "100 GB", 200: "200 GB"}
CLOSING = {"perguntar": "Perguntar", "bandeja": "Ficar perto do relógio", "sair": "Fechar completamente"}
CLICK_SIZES = {"pequeno": "Pequeno", "medio": "Médio", "grande": "Grande"}
POWERS = {"fraco": "Fraco", "medio": "Médio", "forte": "Forte"}
DEFAULTS = {"tipo": "tela", "sistema": True, "mic": False, "mic_codigo": "padrao", "cursor": True, "cliques": True,
            "zoom": "nao", "fps": 30, "qualidade": "", "limite": 0, "contagem": 3, "formato": next(iter(motor.SHAPES)), "area": None,
            "camera": False, "camera_codigo": "", "camera_tamanho": "media", "camera_forma": "bolinha", "camera_espelho": True,
            "camera_x": 1.0, "camera_y": 1.0, "teclas": False,
            "texto": "", "texto_ligado": True, "texto_ritmo": 130, "texto_letra": "media",
            "tamanho": "original", "salvar_como": "video", "salvar_qualidade": "boa", "salvar_tamanho": "original", "gif_tamanho": "medio",
            "pasta_videos": "", "pasta_fotos": "",  # vazia = Downloads
            "clique_cor": "#ff3b3b", "clique_tamanho": "medio", "zoom_forca": "medio", "moldura": True, "desenho_cor": "#ff3b3b",
            "replay": False, "replay_tempo": 300, "iniciar": False, "cortar_aviso": True, "por_jogo": False, "aviso_espaco": 0, "separar_som": False, "ao_fechar": "perguntar", **{f"tecla_{name}": plain for name, (_number, _text, plain) in KEYS.items()}}



def icon_path(_root=None) -> Path | None:
    """O ícone do Foco no tema atual; ocupa o lugar do ícone do Reels Studio dentro deste programa."""
    return next((path for path in (APP_DIR / f"foco_{theme.MODE}.ico", APP_DIR / "foco_escuro.ico") if path.is_file()), None)


def shortcut_icon() -> None:
    """Troca o ícone dos atalhos do Foco que já existem e abrem este programa."""
    icon = icon_path()
    programs = Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
    links = [folder / SHORTCUT for folder in (theme.desktop_folder(), programs) if folder and (folder / SHORTCUT).is_file()]
    if icon and links:
        Thread(target=lambda: [theme.update_shortcut_icon(icon, APP_DIR / "foco_app.pyw", link) for link in links], daemon=True).start()


START_KEY, START_NAME = r"Software\Microsoft\Windows\CurrentVersion\Run", "Foco"
HIDDEN = "--escondido"  # aberto pelo Windows ao ligar: fica só perto do relógio


def start_with_windows(on: bool) -> bool:
    """Liga ou desliga a abertura junto com o Windows, só para esta pessoa. Nunca tira a de outra pasta."""
    exe = ROOT / "Foco.exe"
    command = f'"{exe}" {HIDDEN}' if exe.is_file() else f'"{sys.executable}" "{Path(__file__).resolve()}" {HIDDEN}'
    try:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, START_KEY, 0, winreg.KEY_READ | winreg.KEY_WRITE) as key:
            try:
                now = str(winreg.QueryValueEx(key, START_NAME)[0])
            except OSError:
                now = ""
            if on and now != command:
                winreg.SetValueEx(key, START_NAME, 0, winreg.REG_SZ, command)
            elif not on and (now == command or f"{ROOT}\\".lower() in now.lower()):
                winreg.DeleteValue(key, START_NAME)
        return True
    except OSError:
        return False


SHORTCUT = "Foco - Gravar tela.lnk"
theme.icon_path = icon_path
user32 = motor.user32
user32.GetAncestor.argtypes, user32.GetAncestor.restype = [ctypes.c_void_p, ctypes.c_uint], ctypes.c_void_p
user32.SetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_long]


def load_settings() -> dict:
    values = dict(DEFAULTS)
    try:
        saved = json.loads(SETTINGS.read_text(encoding="utf-8"))
        values.update({key: saved[key] for key in DEFAULTS if key in saved
                       and (DEFAULTS[key] is None or type(saved[key]) is type(DEFAULTS[key]))})
    except (OSError, ValueError, TypeError):
        pass
    for key, allowed in (("tipo", KINDS), ("zoom", ZOOMS), ("qualidade", QUALITIES), ("limite", LIMITS), ("contagem", COUNTS),
                         ("fps", (30, 60)), ("formato", motor.SHAPES), ("camera_tamanho", CAMERA_SIZES), ("camera_forma", CAMERA_SHAPES),
                         ("texto_letra", LETTERS), ("texto_ritmo", range(60, 261)), ("tamanho", RECORD_SIZES),
                         ("salvar_como", FORMATS), ("salvar_qualidade", SAVE_QUALITIES), ("salvar_tamanho", SAVE_SIZES),
                         ("gif_tamanho", GIF_SIZES), ("clique_cor", INKS), ("clique_tamanho", CLICK_SIZES), ("zoom_forca", POWERS),
                         ("desenho_cor", INKS), ("replay_tempo", MINUTES), ("ao_fechar", CLOSING), ("aviso_espaco", SPACES)):
        if values[key] not in allowed:
            values[key] = DEFAULTS[key] if key != "qualidade" else motor.best_quality()
    for name, (_number, _text, plain) in KEYS.items():
        key = values[f"tecla_{name}"]
        if key and (not reels_keys.split(key) or key == "Alt+F4"):
            values[f"tecla_{name}"] = plain
    box = values["area"]
    if not (isinstance(box, list) and len(box) == 4 and all(isinstance(part, int) for part in box)):
        values["area"] = None
    values["camera"] = False  # abrir o Foco nunca liga a câmera sozinho
    return values


def handle(window) -> int:
    window.update_idletasks()
    return user32.GetAncestor(window.winfo_id(), 2)


def private(window) -> bool:
    """Fica na tela, mas fora da gravação."""
    return motor.hide_from_capture(handle(window))


def round_window(window, radius: int) -> None:
    """Recorta a janela sem moldura com cantos redondos."""
    window.update_idletasks()
    make = ctypes.windll.gdi32.CreateRoundRectRgn
    make.restype = ctypes.c_void_p
    width = max(window.winfo_width(), window.winfo_reqwidth()) if window.winfo_width() < 2 else window.winfo_width()
    height = window.winfo_reqheight() if window.winfo_height() < 2 else window.winfo_height()
    user32.SetWindowRgn(ctypes.c_void_p(handle(window)), ctypes.c_void_p(make(0, 0, width + 1, height + 1, radius, radius)), 1)


def options_sound(result: motor.Result) -> bool:
    return any(check.text.endswith("gravado certinho.") for check in result.checks)


def size_text(size: int) -> str:
    return f"{size / (1 << 30):.1f} GB".replace(".", ",") if size >= 1 << 30 else f"{round(size / (1 << 20))} MB"


def short_path(path: Path) -> str:
    text = str(path)
    return text if len(text) <= 34 else f"{text[:10]}…{text[-23:]}"


def key_of(options: dict, text: str):
    return next(key for key, value in options.items() if value == text)


class Hotkeys(Thread):
    """Atalhos que valem com qualquer programa na frente."""

    def __init__(self, events: queue.Queue, keys: dict):
        super().__init__(daemon=True)
        self.events, self.map, self.identity, self.ready, self.done = events, keys, 0, Event(), Event()
        self.start()

    def run(self) -> None:
        self.identity = motor.kernel32.GetCurrentThreadId()
        user32.PeekMessageW(ctypes.byref(wintypes.MSG()), None, 0, 0, 0)  # cria a fila antes de alguém mandar parar
        loose = {number: key for number, key in self.map.items()
                 if key and not (reels_keys.exclusive(key) and reels_keys.register(user32, number, key))}
        if loose:
            Thread(target=self.watch, args=(loose,), daemon=True).start()
        self.ready.set()
        message = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            if message.message == 0x0312:
                self.events.put(("tecla", message.wParam))
        for number in self.map:
            user32.UnregisterHotKey(None, number)

    def watch(self, keys: dict) -> None:
        """Tecla sozinha, botão do mouse ou combinação que outro programa já pegou: só olha, sem tirar a tecla de ninguém."""
        before = set(keys)  # a que já estava apertada não conta
        while not self.done.wait(0.01):
            now = {number for number, key in keys.items() if reels_keys.active(key)}
            for number in now - before:
                self.events.put(("tecla", number))
            before = now

    def stop(self) -> None:
        self.done.set()
        self.ready.wait(1)
        if self.identity:
            user32.PostThreadMessageW(self.identity, 0x0012, 0, 0)
            self.join(1)


class AreaPicker(tk.Toplevel):
    """Escurece todas as telas e deixa a pessoa desenhar o retângulo."""

    HOLE = "#010203"

    def __init__(self, app, shape: str, on_done):
        super().__init__(app.window)
        self.on_done, self.shape = on_done, motor.SHAPES[shape]
        screens = [screen.rect for screen in motor.monitors()]
        self.left, self.top = min(box[0] for box in screens), min(box[1] for box in screens)
        width = max(box[0] + box[2] for box in screens) - self.left
        height = max(box[1] + box[3] for box in screens) - self.top
        self.overrideredirect(True)
        self.geometry(f"{width}x{height}{self.left:+d}{self.top:+d}")
        self.attributes("-topmost", True, "-alpha", 0.55, "-transparentcolor", self.HOLE)
        self.canvas = tk.Canvas(self, background="#000000", highlightthickness=0, cursor="crosshair")
        self.canvas.pack(fill="both", expand=True)
        main = screens[0]
        self.hint = self.canvas.create_text(main[0] - self.left + main[2] // 2, main[1] - self.top + main[3] // 2, fill="#ffffff",
                                            font=(theme.FONT, 20, "bold"), justify="center",
                                            text="Segure o botão do mouse e arraste em volta do que quer gravar\nPara desistir, aperte Esc")
        self.box = self.canvas.create_rectangle(0, 0, 0, 0, outline="#ff3b3b", width=3, fill=self.HOLE, state="hidden")
        self.label = self.canvas.create_text(0, 0, fill="#ffffff", font=(theme.FONT, 14, "bold"), state="hidden")
        self.start = self.rect = None
        self.canvas.bind("<ButtonPress-1>", self.press)
        self.canvas.bind("<B1-Motion>", self.drag)
        self.canvas.bind("<ButtonRelease-1>", self.release)
        self.canvas.bind("<ButtonPress-3>", lambda _event: self.finish(None))
        self.bind("<Escape>", lambda _event: self.finish(None))
        self.update_idletasks()
        self.focus_force()
        self.grab_set()

    def press(self, event) -> None:
        self.start = event.x, event.y
        self.canvas.itemconfigure(self.hint, state="hidden")

    def drag(self, event) -> None:
        if self.start is None:
            return
        (x0, y0), wide, high = self.start, self.winfo_width(), self.winfo_height()
        x, y = min(max(event.x, 0), wide), min(max(event.y, 0), high)
        across, down = 1 if x >= x0 else -1, 1 if y >= y0 else -1
        width, height = abs(x - x0), abs(y - y0)
        if self.shape:
            a, b = self.shape
            width = max(width, height * a / b)
            width = min(width, wide - x0 if across > 0 else x0, (high - y0 if down > 0 else y0) * a / b)
            height = width * b / a
        x, y, width, height = round(min(x0, x0 + across * width)), round(min(y0, y0 + down * height)), round(width), round(height)
        self.rect = x, y, width, height
        self.canvas.coords(self.box, x, y, x + width, y + height)
        self.canvas.coords(self.label, x + width // 2, y - 16 if y > 34 else y + height + 18)
        self.canvas.itemconfigure(self.label, text="Solte para usar esta parte", state="normal")
        self.canvas.itemconfigure(self.box, state="normal")

    def release(self, _event) -> None:
        if self.rect and min(self.rect[2:]) >= 64:
            x, y, width, height = self.rect
            self.finish((x + self.left, y + self.top, width, height))
        else:  # clique sem arrastar: deixa tentar de novo
            self.start = self.rect = None
            self.canvas.itemconfigure(self.box, state="hidden")
            self.canvas.itemconfigure(self.label, state="hidden")
            self.canvas.itemconfigure(self.hint, state="normal")

    def finish(self, rect) -> None:
        self.grab_release()
        self.destroy()
        self.on_done(rect)


class Border:
    """Moldura vermelha em volta do que está sendo gravado. Não atrapalha o clique nem sai no vídeo."""

    def __init__(self, app, rect, *, inside: bool):
        x, y, width, height = rect
        line = theme.px(app.window, 3)
        out = 0 if inside else line
        self.sides = []
        for left, top, wide, high in ((x - out, y - out, width + 2 * out, line), (x - out, y + height + out - line, width + 2 * out, line),
                                      (x - out, y - out, line, height + 2 * out), (x + width + out - line, y - out, line, height + 2 * out)):
            side = tk.Toplevel(app.window, background="#ff3b3b")
            side.overrideredirect(True)
            side.geometry(f"{wide}x{high}{left:+d}{top:+d}")
            side.attributes("-topmost", True, "-alpha", 0.9)
            window = handle(side)
            user32.SetWindowLongW(window, -20, user32.GetWindowLongW(window, -20) | 0x080800A0)  # atravessa o clique, sem foco
            if not private(side) and inside:
                side.destroy()  # Windows antigo: melhor sem moldura do que com ela no vídeo
                continue
            self.sides.append(side)

    def close(self) -> None:
        for side in self.sides:
            side.destroy()


class Bar(tk.Toplevel):
    """A janela encolhida durante a gravação: fica por cima de tudo, dá para arrastar e não sai no vídeo."""

    def __init__(self, app, recorder):
        super().__init__(app.window, background=theme.EDGE)
        self.app, self.recorder = app, recorder
        p = lambda value: theme.px(self, value)
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        body = tk.Frame(self, background=theme.CARD)
        body.pack(padx=1, pady=1)
        self.lights = [theme.photo(self, theme.flatten(theme.rounded(p(12), p(12), p(6), color), theme.CARD))
                       for color in ("#ff3b3b", theme.ACCENT_SOFT, theme.ERROR)]
        self.dot = tk.Label(body, image=self.lights[0], background=theme.CARD)
        self.dot.pack(side="left", padx=(p(18), p(9)))
        words = tk.Frame(body, background=theme.CARD)
        words.pack(side="left", padx=(0, p(10)), pady=p(6))
        self.time_text, self.title_text = tk.StringVar(value="00:00"), tk.StringVar(value="Começando…")
        tk.Label(words, textvariable=self.time_text, font=(theme.FONT, 17, "bold"), background=theme.CARD, foreground=theme.TEXT,
                 width=6, anchor="w", pady=0).pack(anchor="w")
        tk.Label(words, textvariable=self.title_text, font=(theme.FONT, 8), background=theme.CARD, foreground=theme.MUTED,
                 width=14, anchor="w", pady=0).pack(anchor="w")
        self.meters = {}
        for name, picture, on, tip in (("mic", "mic", recorder.options.mic, "Sua voz: a barrinha mexe quando você fala"),
                                       ("sistema", "som", recorder.options.system, "Som do computador: a barrinha mexe quando algo toca")):
            if on:
                box = tk.Frame(body, background=theme.CARD)
                box.pack(side="left", padx=(0, p(10)))
                symbol = desenho.icon(self, picture, 14, theme.MUTED, theme.CARD)
                meter = Meter(box, 34, 5)
                label = tk.Label(box, image=symbol, background=theme.CARD)
                label.image = symbol
                label.pack()
                meter.pack(pady=(p(3), 0))
                theme.tooltip(box, tip)
                self.meters[name] = meter
        if app.has_text():
            self.read = desenho.RoundButton(body, "texto", 36, app.toggle_text, background=theme.CARD, tip="Mostrar ou esconder o texto para ler")
            self.read.pack(side="left", padx=(p(2), p(6)), pady=p(8))
        self.draw = desenho.RoundButton(body, "caneta", 36, app.toggle_drawing, background=theme.CARD, tip="Desenhar na tela")
        self.draw.pack(side="left", padx=(p(2), 0), pady=p(8))
        self.pause = desenho.RoundButton(body, "pausar", 36, app.toggle_pause, background=theme.CARD,
                                         tip=lambda: "Continuar gravando" if recorder.state == "pausado" else "Pausar")
        self.pause.pack(side="left", padx=(p(8), p(8)), pady=p(8))
        self.stop = desenho.RoundButton(body, "parar", 44, app.stop_recording, background=theme.CARD, kind="vermelho", tip="Parar e salvar")
        self.stop.pack(side="left", padx=(0, p(14)), pady=p(8))
        for widget in (body, words, self.dot, *words.winfo_children()):
            widget.bind("<ButtonPress-1>", self.hold)
            widget.bind("<B1-Motion>", self.drag)
            widget.configure(cursor="fleur")
        self.place_near(recorder.source)
        round_window(self, theme.px(self, 26))
        self.hidden = private(self)

    def place_near(self, source) -> None:
        self.update_idletasks()
        width, height, gap = self.winfo_reqwidth(), self.winfo_reqheight(), theme.px(self, 12)
        x, y, wide, high = source.rect
        screens = [screen.rect for screen in motor.monitors()]
        screen = next((box for box in screens if box[0] <= x + wide // 2 < box[0] + box[2]
                       and box[1] <= y + high // 2 < box[1] + box[3]), screens[0])
        left, top = x + (wide - width) // 2, screen[1] + gap
        if source.kind != "tela":  # do lado de fora quando cabe
            if y + high + gap + height < screen[1] + screen[3] - theme.px(self, 48):
                top = y + high + gap
            elif y - gap - height > screen[1]:
                top = y - gap - height
        left = min(max(left, screen[0] + gap), screen[0] + screen[2] - width - gap)
        self.geometry(f"{left:+d}{top:+d}")

    def below(self, window) -> None:
        """Sai de cima do texto para ler."""
        self.update_idletasks()
        window.update_idletasks()
        left, top, gap = self.winfo_x(), self.winfo_y(), theme.px(self, 8)
        x, y = window.winfo_x(), window.winfo_y()
        if left < x + window.wide and x < left + self.winfo_width() and top < y + window.high and y < top + self.winfo_height():
            self.geometry(f"{left:+d}{y + window.high + gap:+d}")
            self.update_idletasks()

    def hold(self, event) -> None:
        self.grip = event.x_root - self.winfo_x(), event.y_root - self.winfo_y()

    def drag(self, event) -> None:
        self.geometry(f"{event.x_root - self.grip[0]:+d}{event.y_root - self.grip[1]:+d}")
        self.update_idletasks()
        if self.app.board is not None:
            self.app.board.follow()

    def refresh(self) -> None:
        state = self.recorder.state
        self.title_text.set({"gravando": "Gravando", "pausado": "Pausado", "pausando": "Pausando…", "abrindo": "Começando…"}.get(
            state, "Salvando…") if state != "gravando" or not self.recorder.asleep() else "Abra o programa")
        if state == "abrindo" and self.recorder.camera is not None and not self.recorder.camera.ready.is_set():
            self.title_text.set("Ligando câmera")
        self.time_text.set(motor.clock(self.recorder.elapsed()))
        self.dot.configure(image=self.lights[2 if state == "pausado" else int(state == "gravando" and time.time() * 2 % 2 >= 1)])
        ready = state in ("gravando", "pausado")
        self.draw.set(enabled=ready)
        self.pause.set(name="continuar" if state == "pausado" else "pausar", enabled=ready)
        self.stop.set(enabled=ready)
        for name, meter in self.meters.items():
            meter.show(self.recorder.level(name) if state == "gravando" else 0)
        if self.app.bubble is not None:
            self.app.bubble.refresh()
        if self.app.board is not None:
            self.app.board.lift()
        if self.app.reader is not None:
            self.app.reader.lift()
        self.lift()


class Meter(tk.Canvas):
    """Medidor de volume deitado."""

    def __init__(self, parent, width: int, height: int):
        self.wide, self.high = theme.px(parent, width), theme.px(parent, height)
        super().__init__(parent, width=self.wide, height=self.high, background=theme.HOVER, highlightthickness=0)
        self.level = self.create_rectangle(0, 0, 0, self.high, fill=theme.GOOD, width=0)
        self.value = 0.0

    def show(self, peak: float) -> None:
        self.value = max(min(1.0, peak ** 0.5), self.value * 0.8)  # sobe na hora, desce macio
        self.coords(self.level, 0, 0, round(self.wide * self.value), self.high)


class Foco:
    def __init__(self, window: tk.Tk, *, hotkeys: bool = True, hidden: bool = False):
        self.window = window
        self.values = load_settings()
        self.use_places()
        self.events: queue.Queue = queue.Queue()
        self.recorder = self.bar = self.border = self.counter = self.ear = None
        self.reader = None  # texto para ler
        self.bubble = self.board = self.eye = self.eye_view = self.cutter = None  # câmera, desenho e corte: só quando usados
        self.cameras: list = []
        self.result: motor.Result | None = None
        self.thumb = None
        self.pending: list = []  # gravações que não terminaram
        self.recent: list = []
        self.busy = ""  # "salvando", "foto" ou ""
        self.last_part = "gravar"
        self.replay = self.note_box = None  # últimos minutos
        self.replay_wait, self.replay_error, self.replay_lock = 0.0, "", Lock()
        self.seen = foco_programa.Seen()
        self.saved_path, self.space_told = None, 0
        self.updates = None  # só no programa aberto de verdade: ver main
        self.tray, self.tray_failed, self.last_close = None, False, False
        window.bind("<Unmap>", self.hidden, add="+")
        self.replay_starting = self.replay_saving = self.replay_clean = False
        window.withdraw()
        theme.set_mode(window, theme.load_preference(ROOT))
        theme.window(window, "Foco - Gravar tela")
        self.tile_style()
        window.resizable(False, False)
        window.protocol("WM_DELETE_WINDOW", self.close)
        window.bind("<Escape>", lambda _event: self.home() if self.showing in ("ajustes", "texto", "fechar") else
                    self.show_again() if self.showing in ("cortar", "outro") else None)
        # As dicas que abrem durante a gravação também ficam fora do vídeo.
        window.bind_class("Toplevel", "<Map>", lambda event: private(event.widget) if self.recorder is not None else None, add="+")
        self.screens, self.apps, self.mics = motor.monitors(), [], []
        self.page, self.keys, self.meter = None, None, None
        self.home()
        window.update_idletasks()
        left, top, width, height = theme.work_area(window)
        window.geometry(f"+{left + max(0, width - self.size[0]) // 2}+{top + max(0, height - self.size[1] - self.p(36)) // 2}")
        if not hidden:
            window.deiconify()
        window.update()
        self.settle()  # de novo com a janela aberta, quando os textos já sabem a largura
        theme.dark_title(window, redraw=True)
        Thread(target=self.prepare, daemon=True).start()
        self.keys = Hotkeys(self.events, {number: self.values[f"tecla_{name}"] for name, (number, _text, _plain) in KEYS.items()}) if hotkeys else None
        self.timer = self.window.after(80, self.poll)

    def prepare(self) -> None:
        """Coisas demoradas que não podem segurar a abertura."""
        self.events.put(("mics", motor.microphones()))
        self.events.put(("pendentes", motor.unfinished(ROOT)))
        motor.direct(ROOT)
        motor.encoder(ROOT)

    # ---------- peças ----------
    def tile_style(self) -> None:
        """Cartão com o desenho em cima e o nome embaixo; o resto vem do tema."""
        style = ttk.Style(self.window)
        style.layout("Foco.Tile.TRadiobutton", style.layout("Bg.Segment.TRadiobutton"))
        style.configure("Foco.Tile.TRadiobutton", font=theme.BOLD, foreground=theme.MUTED, background=theme.BG, anchor="center",
                        padding=(self.p(6), self.p(11)), width=0)
        style.layout("Foco.Item.TButton", style.layout("Item.TButton"))
        style.configure("Foco.Item.TButton", font=theme.BODY, foreground=theme.TEXT, background=theme.CARD, anchor="w",
                        padding=(self.p(10), self.p(6)))
        style.map("Foco.Item.TButton", background=[("active", theme.CARD)])
        style.map("Foco.Tile.TRadiobutton", foreground=[("selected", theme.TEXT), ("active", theme.TEXT)],
                  background=[("active", theme.BG)])

    def p(self, value: float) -> int:
        return theme.px(self.window, value)

    def new_page(self, title: str = "Foco", *, back=None) -> tk.Frame:
        self.close_text()
        if self.page is not None:
            self.scroll.destroy()
        p = self.p
        self.meter = self.eye_view = self.cutter = None
        self.scroll = theme.ScrollPage(self.window)  # só rola se a tela for baixa demais
        self.scroll.after_cancel(self.scroll.timer)  # quem avisa que o conteúdo mudou é settle: parado, custo zero
        self.scroll.timer = None
        self.scroll.pack(fill="both", expand=True)
        self.page = tk.Frame(self.scroll.inner, background=theme.BG)
        self.page.pack(fill="both", expand=True, padx=p(16), pady=(p(10), p(14)))
        head = tk.Frame(self.page, background=theme.BG)
        head.pack(fill="x", pady=(0, p(8)))
        if back is not None:
            desenho.RoundButton(head, "voltar", 34, back, background=theme.BG, kind="liso", tip="Voltar (Esc)").pack(side="left", padx=(0, p(8)))
        else:
            self.logo = theme.logo(head, p(28))
            tk.Label(head, image=self.logo, background=theme.BG).pack(side="left", padx=(0, p(9)))
        tk.Label(head, text=title, font=theme.TITLE, background=theme.BG, foreground=theme.TEXT).pack(side="left")
        self.tools = tk.Frame(head, background=theme.BG)
        self.tools.pack(side="right")
        return self.page

    def columns(self, page: tk.Frame, need: int = 600) -> tuple[tk.Frame, tk.Frame]:
        """Onde pôr as duas metades da página: uma embaixo da outra ou, se a tela é baixa, lado a lado."""
        _x, _y, width, room = theme.work_area(self.window)
        if room >= self.p(need) or width < self.p(760):
            return page, page
        both = tk.Frame(page, background=theme.BG)
        both.pack(fill="x")
        sides = tk.Frame(both, background=theme.BG), tk.Frame(both, background=theme.BG)
        for column, side in enumerate(sides):
            both.columnconfigure(column, weight=1, uniform="lado", minsize=self.p(360))
            side.grid(row=0, column=column, sticky="new", padx=(0 if not column else self.p(16), 0))
        return sides

    def heading(self, parent, text: str) -> None:
        tk.Label(parent, text=text, font=theme.BOLD, background=theme.CARD, foreground=theme.TEXT).pack(anchor="w", pady=(0, self.p(3)))

    def tool(self, name: str, tip: str, command, *, chosen: bool = False) -> None:
        button = desenho.RoundButton(self.tools, name, 34, command, background=theme.BG, kind="liso", tip=tip)
        button.set(chosen=chosen)
        button.pack(side="left", padx=(self.p(4), 0))

    def settle(self) -> None:
        """Ajusta a janela ao conteúdo sem tirá-la do lugar."""
        self.window.update_idletasks()
        width = max(self.p(392), self.page.winfo_reqwidth() + 2 * self.p(16))
        side, top, span, room = theme.work_area(self.window)
        height = min(self.page.winfo_reqheight() + self.p(24), room - self.p(36))
        self.size = width, height
        if not self.window.winfo_viewable():
            self.window.geometry(f"{width}x{height}")
        else:  # cresce para os dois lados, e nunca para fora da tela
            old, x, y = self.window.winfo_width(), self.window.winfo_x(), self.window.winfo_y()
            if width != old:
                x += (old - width) // 2
                if side <= self.window.winfo_x() < side + span:  # em outro monitor, fica onde a pessoa pôs
                    x = max(side, min(x, side + span - width - self.p(12)))
            y -= max(0, min(y + height + self.p(36) - top - room, y - top))
            self.window.geometry(f"{width}x{height}{x:+d}{y:+d}")
        self.window.update_idletasks()
        self.scroll.refresh()

    def symbol(self, parent, name: str, size: int = 20, color: str = "TEXT", background: str = "CARD") -> tk.Label:
        picture = desenho.icon(parent, name, size, getattr(theme, color), getattr(theme, background))
        label = tk.Label(parent, image=picture, background=getattr(theme, background))
        label.image = picture
        return label

    def switch_theme(self) -> None:
        theme.set_mode(self.window, "claro" if theme.MODE == "escuro" else "escuro")
        theme.save_preference(ROOT, theme.MODE)
        self.tile_style()
        shortcut_icon()
        self.home()

    def switch(self, parent, text: str, key: str, *, icon: str = "", tip: str = "", after=None) -> tk.Frame:
        """Linha com desenho, nome e chave de liga/desliga."""
        p = self.p
        row = tk.Frame(parent, background=theme.CARD)
        row.pack(fill="x", pady=p(3))
        value = tk.BooleanVar(value=self.values[key])

        def changed() -> None:
            self.values[key] = value.get()
            self.keep()
            if after:
                after()

        parts = []
        if icon:
            parts.append(self.symbol(row, icon, 20, "MUTED"))
            parts[0].pack(side="left", padx=(0, p(10)))
        parts.append(tk.Label(row, text=text, font=theme.BODY, background=theme.CARD, foreground=theme.TEXT))
        parts[-1].pack(side="left")
        box = ttk.Checkbutton(row, variable=value, command=changed)
        box.pack(side="right")
        box.value = value  # o Tk esquece a variável se ninguém a guardar
        for part in parts:
            part.bind("<Button-1>", lambda _event: box.invoke())
        if tip:
            theme.tooltip(row, tip)
        return row

    def choose(self, parent, text: str, key: str, options: dict, tip: str = "", after=None) -> None:
        p = self.p
        row = tk.Frame(parent, background=theme.CARD)
        row.pack(fill="x", pady=p(3))
        tk.Label(row, text=text, font=theme.BODY, background=theme.CARD, foreground=theme.TEXT).pack(side="left")
        if tip:
            theme.tooltip(row, tip)
        self.picker(row, key, options, 22, after).pack(side="right")

    def picker(self, parent, key: str, options: dict, width: int, after=None) -> ttk.Combobox:
        """Caixa de escolha que lembra a última opção."""
        box = ttk.Combobox(parent, state="readonly", font=theme.BODY if width > 20 else (theme.FONT, 9), values=list(options.values()), width=width)
        box.set(options[self.values[key]])

        def changed(_event) -> None:
            self.values[key] = key_of(options, box.get())
            box.selection_clear()
            self.keep()
            if after:
                after()

        box.bind("<<ComboboxSelected>>", changed)
        return box

    # ---------- tela inicial ----------
    def home(self) -> None:
        p = self.p
        page = self.new_page()
        self.showing = "inicio"
        self.tool("texto", "Texto para ler: vai aparecer enquanto você grava" if self.has_text() else "Texto para ler enquanto grava",
                  self.write_text, chosen=self.has_text())
        self.tool("sol" if theme.MODE == "escuro" else "lua", "Tema claro" if theme.MODE == "escuro" else "Tema escuro", self.switch_theme)
        self.tool("ajustes", "Ajustes", self.adjust)
        self.recover_place = tk.Frame(page, background=theme.BG)
        self.recover_place.pack(fill="x")
        page, other = self.columns(page)

        row = tk.Frame(page, background=theme.BG)
        row.pack(fill="x")
        self.kind = tk.StringVar(value=self.values["tipo"])
        self.tiles = []
        for column, (key, text) in enumerate(KINDS.items()):
            row.columnconfigure(column, weight=1, uniform="tipo")
            idle = desenho.icon(row, key, 30, theme.MUTED, theme.RAISED)
            chosen = desenho.icon(row, key, 30, theme.TEXT, theme.ACCENT_SOFT)
            over = desenho.icon(row, key, 30, theme.TEXT, theme.HOVER)
            tile = ttk.Radiobutton(row, text=text, value=key, variable=self.kind, style="Foco.Tile.TRadiobutton", compound="top",
                                   image=(idle, "selected", chosen, "active", over), command=self.kind_changed)
            tile.grid(row=0, column=column, sticky="ew", padx=(0 if not column else p(8), 0))
            theme.tooltip(tile, TIPS[key])
            self.tiles.append((tile, idle, chosen, over))
        self.choice = tk.Frame(page, background=theme.BG)
        self.choice.pack(fill="x", pady=(p(8), 0))

        self.time_label = tk.Label(page, text="00:00", font=(theme.FONT, 32, "bold"), background=theme.BG, foreground=theme.TEXT, pady=0)
        self.time_label.pack(pady=(p(4), p(2)))
        row = tk.Frame(page, background=theme.BG)
        row.pack()
        desenho.RoundButton(row, "foto", 44, self.take_photo, background=theme.BG, tip="Tirar uma foto em vez de gravar").pack(side="left")
        self.record_button = desenho.RoundButton(row, "", 88, self.begin, background=theme.BG, tip="Começar a gravar")
        self.record_button.pack(side="left", padx=p(26))
        desenho.RoundButton(row, "pasta", 44, self.open_folder, background=theme.BG, tip="Ver onde ficam os vídeos gravados").pack(side="left")
        self.status = tk.StringVar(value=self.hint())
        self.status_line = theme.autowrap(tk.Label(page, textvariable=self.status, font=(theme.FONT, 9), background=theme.BG,
                                                   foreground=theme.MUTED, justify="center"))
        self.status_line.pack(fill="x", pady=(p(6), p(6)))
        row = tk.Frame(page, background=theme.BG)
        row.pack(fill="x", pady=(0, p(8)))
        for column, (key, options, width, tip) in enumerate((
                ("qualidade", QUALITIES, 15, "Leve: para computador fraco. Máxima: a imagem mais limpa, num arquivo maior"),
                ("tamanho", RECORD_SIZES, 14, "Tamanho da tela é a imagem como ela é. HD deixa menor. Full HD é o mais usado para postar"),
                ("fps", MOTION, 9, "60 quadros deixa o movimento mais liso, bom para jogos, mas pesa mais no computador"))):
            row.columnconfigure(column, weight=width)
            box = self.picker(row, key, options, width)
            box.grid(row=0, column=column, sticky="ew", padx=(0 if not column else p(6), 0))
            theme.tooltip(box, tip)

        card = theme.Card(other, padx=14, pady=7)
        card.pack(fill="x")
        self.sound_card = card.body
        self.switch(card.body, "Som do computador", "sistema", icon="som", tip="Grava o que você ouve: música, vídeo, jogo")
        self.switch(card.body, "Minha voz", "mic", icon="mic", tip="Grava o que você fala no microfone", after=self.mic_switched)
        self.mic_place = tk.Frame(card.body, background=theme.CARD)
        self.mic_place.pack(fill="x")
        self.mic_changed()
        self.switch(card.body, "Minha câmera", "camera", icon="camera", tip="Você aparece no canto do vídeo", after=self.camera_switched)
        self.camera_place = tk.Frame(card.body, background=theme.CARD)
        self.camera_place.pack(fill="x")
        self.camera_changed()
        self.switch(card.body, "Guardar os últimos minutos", "replay", icon="desfazer", after=self.replay_switched,
                    tip="Deixa a tela guardada o tempo todo. Aconteceu algo legal? Aperte a tecla e salve o que já passou")
        self.replay_place = tk.Frame(card.body, background=theme.CARD)
        self.replay_place.pack(fill="x")
        self.replay_changed_here()
        self.show_pending()
        self.kind_changed()

    def hint(self) -> str:
        if self.values["replay"]:
            key = self.values["tecla_replay"]
            return "Guardando a tela o tempo todo. " + (f"Para salvar o que passou, aperte {key}." if key else "Para salvar o que passou, use o botão abaixo.")
        return "Clique no botão vermelho para gravar" + (f" ou aperte {self.values['tecla_gravar']}." if self.values["tecla_gravar"] else ".")

    def say(self, text: str, *, error: bool = False) -> None:
        if self.showing == "inicio":
            self.status.set(text)
            self.status_line.configure(foreground=theme.ERROR if error else theme.MUTED)
            self.settle()

    def kind_changed(self) -> None:
        p = self.p
        for child in self.choice.winfo_children():
            child.destroy()
        kind = self.values["tipo"] = self.kind.get()
        self.pick_box = None
        if kind == "area":
            shape = ttk.Combobox(self.choice, state="readonly", font=theme.BODY, values=list(motor.SHAPES), width=17)
            shape.set(self.values["formato"])

            def changed(_event) -> None:
                self.values["formato"] = shape.get()
                self.keep()

            shape.bind("<<ComboboxSelected>>", changed)
            shape.pack(side="left")
            theme.tooltip(shape, "Onde o vídeo vai ser postado")
            box = self.values["area"]
            ttk.Button(self.choice, text="Marcar outra parte" if box else "Marcar a parte da tela", style="Bg.TButton",
                       command=self.draw_area).pack(side="left", fill="x", expand=True, padx=(p(8), 0))
        elif kind == "janela" or len(self.screens) > 1:
            fill = self.fill_windows if kind == "janela" else self.fill_screens
            self.pick_box = ttk.Combobox(self.choice, state="readonly", font=theme.BODY, postcommand=fill)
            self.pick_box.bind("<<ComboboxSelected>>", lambda _event: self.pick_box.selection_clear())
            self.pick_box.pack(fill="x")
            fill()
        else:
            tk.Frame(self.choice, background=theme.BG, height=1).pack()
        self.keep()
        self.settle()

    def fill_screens(self) -> None:
        self.screens = motor.monitors()
        self.pick_box.configure(values=[screen.name for screen in self.screens])
        if self.pick_box.current() < 0:
            self.pick_box.current(0)

    def fill_windows(self) -> None:
        chosen = self.apps[self.pick_box.current()].hwnd if 0 <= self.pick_box.current() < len(self.apps) else 0
        self.apps = motor.windows()
        self.pick_box.configure(values=[item.name if len(item.name) < 64 else item.name[:63] + "…" for item in self.apps])
        place = next((index for index, item in enumerate(self.apps) if item.hwnd == chosen), 0)
        if self.apps:
            self.pick_box.current(place)
        else:
            self.pick_box.set("Nenhum programa aberto")

    def mic_switched(self) -> None:
        self.mic_changed()
        if self.values["mic"]:  # confere de novo quais estão ligados agora
            Thread(target=lambda: self.events.put(("mics", motor.microphones())), daemon=True).start()

    def mic_changed(self) -> None:
        """Com o microfone ligado aparecem a escolha do aparelho e o medidor."""
        for child in self.mic_place.winfo_children():
            child.destroy()
        self.mic_place.configure(height=1)
        self.meter = None
        if self.values["mic"]:
            names = [DEFAULT_MIC] + [name for _code, name in self.mics]
            box = ttk.Combobox(self.mic_place, state="readonly", font=theme.BODY, values=names)
            box.current(next((index for index, (code, _name) in enumerate(self.mics, 1) if code == self.values["mic_codigo"]), 0))

            def changed(_event) -> None:
                self.values["mic_codigo"] = self.mics[box.current() - 1][0] if box.current() > 0 else "padrao"
                box.selection_clear()
                self.keep()
                self.listen(False)

            box.bind("<<ComboboxSelected>>", changed)
            box.pack(fill="x", pady=(self.p(3), self.p(6)))
            self.meter = Meter(self.mic_place, 300, 5)
            self.meter.pack(fill="x", pady=(0, self.p(5)))
            self.meter.bind("<Configure>", lambda event: setattr(event.widget, "wide", event.width))
            theme.tooltip(self.meter, "Fale alguma coisa. Se a barra mexer, está funcionando")
        self.settle()

    def camera_switched(self) -> None:
        self.camera_changed()
        if self.values["camera"]:
            def look() -> None:
                import foco_camera
                self.events.put(("cameras", foco_camera.cameras(ROOT)))

            Thread(target=look, daemon=True).start()

    def camera_changed(self) -> None:
        """Com a câmera ligada aparecem a escolha do aparelho e a própria pessoa."""
        for child in self.camera_place.winfo_children():
            child.destroy()
        self.camera_place.configure(height=1)
        self.eye_view = None
        self.watch_camera(False)
        if self.values["camera"] and self.cameras:
            p = self.p
            codes = [code for code, _name in self.cameras]
            if self.values["camera_codigo"] not in codes:
                self.values["camera_codigo"] = codes[0]
            if len(codes) > 1:
                box = ttk.Combobox(self.camera_place, state="readonly", font=theme.BODY, values=[name for _code, name in self.cameras])
                box.current(codes.index(self.values["camera_codigo"]))

                def changed(_event) -> None:
                    self.values["camera_codigo"] = codes[box.current()]
                    self.keep()
                    self.camera_changed()

                box.bind("<<ComboboxSelected>>", changed)
                box.pack(fill="x", pady=(p(3), p(3)))
            row = tk.Frame(self.camera_place, background=theme.CARD)
            row.pack(fill="x", pady=(p(3), p(5)))
            self.eye_text = tk.StringVar(value="Ligando a câmera…")
            self.eye_view = tk.Label(row, background=theme.CARD, borderwidth=0)
            self.eye_view.pack(side="left", padx=(0, p(12)))
            self.eye_blank = theme.photo(row, theme.flatten(theme.rounded(p(84), p(84), p(42) if self.values["camera_forma"] == "bolinha" else p(12),
                                                                          theme.INPUT), theme.CARD))
            self.eye_view.configure(image=self.eye_blank)
            theme.autowrap(tk.Label(row, textvariable=self.eye_text, font=(theme.FONT, 9), background=theme.CARD, foreground=theme.MUTED,
                                    justify="left", anchor="w")).pack(side="left", fill="x", expand=True)
        self.settle()
        if self.eye_view is not None:
            self.scroll.canvas.yview_moveto(1)  # em tela baixa, desce até a câmera

    def watch_camera(self, on: bool) -> None:
        """Só liga a câmera com a chave ligada e esta janela à vista. Aqui nada é guardado."""
        if on and self.eye is None:
            import foco_camera
            self.eye = foco_camera.Camera(ROOT, self.values["camera_codigo"], side=self.p(84), mirror=self.values["camera_espelho"])
            self.eye_seen, self.eye_masks = 0, {}
        elif not on and self.eye is not None:
            self.eye.stop(wait=False)
            self.eye = None
        elif on and self.eye.count != self.eye_seen:
            import foco_telas
            self.eye_seen = self.eye.count
            self.eye_picture = theme.photo(self.eye_view, foco_telas.camera_picture(self.eye.frame, self.eye.side, self.values["camera_forma"],
                                                                                    theme.CARD, self.eye_masks))
            self.eye_view.configure(image=self.eye_picture)
            self.eye_text.set("Você vai aparecer assim. Durante a gravação, arraste para mudar de lugar.")
        elif on and self.eye.over.is_set():
            self.eye_view.configure(image=self.eye_blank)
            self.eye_text.set("A câmera não ligou. Feche outros programas que usam a câmera, desligue esta chave e ligue de novo.")

    def listen(self, on: bool) -> None:
        """O medidor só abre o microfone com a chave ligada e esta janela à vista. Nada é guardado."""
        if on and self.ear is None:
            self.ear = motor.Sound(None, self.values["mic_codigo"])
            self.ear.start()
        elif not on and self.ear is not None:
            self.ear.done.set()
            self.ear = None

    def keep(self) -> None:
        """Guarda os ajustes."""
        try:
            partial = SETTINGS.with_suffix(".part")
            partial.write_text(json.dumps(self.values, ensure_ascii=False), encoding="utf-8")
            os.replace(partial, SETTINGS)
        except OSError:
            pass  # sem gravar o ajuste, o programa continua funcionando

    # ---------- ajustes ----------
    def adjust(self) -> None:
        p = self.p
        page = self.new_page("Ajustes", back=self.home)
        self.showing = "ajustes"
        bar = tk.Frame(page, background=theme.BG)
        bar.pack(fill="x", pady=(0, p(10)))
        self.part = tk.StringVar(value=self.last_part)
        for key, text in PARTS.items():
            ttk.Radiobutton(bar, text=text, value=key, variable=self.part, style="Segment.TRadiobutton",
                            command=self.change_part).pack(side="left", padx=(0, p(5)))
        {"gravar": self.adjust_record, "teclas": self.adjust_keys, "minutos": self.adjust_replay, "salvar": self.adjust_save}[self.last_part](page)
        self.settle()
        self.window.after(30, lambda: page.winfo_exists() and self.settle())  # de novo quando os textos já quebraram as linhas

    def change_part(self) -> None:
        self.last_part = self.part.get()
        self.adjust()

    def box(self, parent, title: str = "") -> tk.Frame:
        card = theme.Card(parent, padx=14, pady=9)
        card.pack(fill="x", pady=(0, self.p(8)))
        if title:
            self.heading(card.body, title)
        return card.body

    def small(self, parent, text: str = "", variable=None) -> tk.Label:
        label = theme.autowrap(tk.Label(parent, text=text, textvariable=variable, font=(theme.FONT, 9), background=parent.cget("background"),
                                        foreground=theme.MUTED, justify="left", anchor="w", width=1))
        label.pack(fill="x", pady=(0, self.p(3)))
        return label

    def adjust_record(self, page) -> None:
        page, other = self.columns(page, 820)
        card = self.box(page, "Mouse e teclado")
        self.switch(card, "Mostrar a setinha do mouse", "cursor")
        self.switch(card, "Marcar onde eu clico", "cliques", tip="Aparece um círculo em cada clique")
        self.choose(card, "Cor do clique", "clique_cor", INKS)
        self.choose(card, "Tamanho do clique", "clique_tamanho", CLICK_SIZES)
        self.choose(card, "Dar zoom", "zoom", ZOOMS, "Aproxima a imagem para mostrar melhor")
        self.choose(card, "Força do zoom", "zoom_forca", POWERS)
        self.switch(card, "Mostrar as teclas que eu aperto", "teclas",
                    tip="Mostra só atalhos e teclas especiais, como Ctrl+C, Enter e F5. O que você digita, como senhas, nunca aparece")
        card = self.box(other, "Gravação")
        self.choose(card, "Esperar antes", "contagem", COUNTS, "Tempo para você se preparar")
        self.choose(card, "Parar sozinho", "limite", LIMITS, "Bom para não esquecer gravando")
        self.switch(card, "Moldura em volta do que grava", "moldura", tip="Só você vê. Ela não sai no vídeo")
        self.switch(card, "Separar o som do jogo e a minha voz", "separar_som", after=self.replay_changed,
                    tip="Depois dá para mudar o volume de cada um. Só funciona com o som do computador e a voz ligados")
        self.choose(card, "Cor para desenhar", "desenho_cor", INKS, "A cor que já vem escolhida ao desenhar na tela")
        card = self.box(other, "Minha câmera")
        self.choose(card, "Formato", "camera_forma", CAMERA_SHAPES)
        self.choose(card, "Tamanho", "camera_tamanho", CAMERA_SIZES)
        self.switch(card, "Como no espelho", "camera_espelho", tip="Desligue se for mostrar algo escrito, para não sair ao contrário")

    def adjust_keys(self, page) -> None:
        p = self.p
        card = self.box(page, "Funcionam com qualquer programa aberto")
        self.key_text = tk.StringVar(value="Clique na tecla e aperte a nova. Vale qualquer uma, até os botões do mouse.")
        for name, (_number, text, _plain) in KEYS.items():
            row = tk.Frame(card, background=theme.CARD)
            row.pack(fill="x", pady=p(3))
            tk.Label(row, text=text, font=theme.BODY, background=theme.CARD, foreground=theme.TEXT).pack(side="left", padx=(0, p(24)))
            reels_keys.KeyButton(row, self.values[f"tecla_{name}"], lambda key, name=name: self.set_key(name, key), self.key_text.set,
                                 waiting=self.keys_wait, note=self.key_note).pack(side="right")
            off = ttk.Button(row, text="Tirar", style="Compact.TButton", command=lambda name=name: self.key_off(name))
            off.pack(side="right", padx=p(6))
            theme.tooltip(off, "Deixar sem tecla")
        self.small(card, variable=self.key_text)
        self.key_text.trace_add("write", lambda *_: self.window.after_idle(lambda: self.showing == "ajustes" and self.settle()))
        ttk.Button(page, text="Voltar às teclas originais", style="Bg.TButton", command=self.keys_back).pack(anchor="w")

    def adjust_replay(self, page) -> None:
        card = self.box(page, "Salvar os últimos minutos")
        self.small(card, "Aconteceu algo legal e você não estava gravando? Com isto ligado, é só apertar a tecla: o Foco salva o que acabou de passar.")
        self.switch(card, "Ligar", "replay", after=self.replay_switched)
        self.choose(card, "Quanto tempo salvar", "replay_tempo", MINUTES, after=self.replay_changed)
        self.switch(card, "Botão Cortar agora no aviso", "cortar_aviso", tip="Depois de salvar, abre o vídeo no Reels Studio para cortar")
        self.switch(card, "Abrir junto com o Windows", "iniciar", after=self.startup_changed,
                    tip="O Foco já abre escondido, perto do relógio, guardando. Só vale com os últimos minutos ligados")
        self.choose(card, "Ao fechar a janela", "ao_fechar", CLOSING)
        row = tk.Frame(card, background=theme.CARD)
        row.pack(fill="x", pady=self.p(3))
        tk.Label(row, text="Tecla para salvar", font=theme.BODY, background=theme.CARD, foreground=theme.TEXT).pack(side="left")
        tk.Label(row, text=self.values["tecla_replay"] or reels_keys.NONE, font=theme.BODY, background=theme.CARD, foreground=theme.MUTED).pack(side="right")
        self.small(card, "Funciona enquanto o Foco estiver aberto, mesmo minimizado. Guarda a tela inteira só no seu computador e apaga o que passou do tempo. "
                         "O som segue as chaves da tela inicial: se “Minha voz” estiver ligada, sua voz também fica guardada.")

    def adjust_save(self, page) -> None:
        p = self.p
        card = self.box(page, "Onde salvar")
        for kind, name in (("videos", "Vídeos"), ("fotos", "Fotos")):
            row = tk.Frame(card, background=theme.CARD)
            row.pack(fill="x", pady=p(3))
            tk.Label(row, text=name, font=theme.BODY, background=theme.CARD, foreground=theme.TEXT).pack(side="left")
            ttk.Button(row, text="Trocar", style="Compact.TButton", command=lambda kind=kind: self.change_place(kind)).pack(side="right")
            if self.values[f"pasta_{kind}"]:
                back = ttk.Button(row, text="Padrão", style="Compact.TButton", command=lambda kind=kind: self.set_place(kind, ""))
                back.pack(side="right", padx=p(6))
                theme.tooltip(back, "Voltar a salvar em Downloads")
            folder = tk.Label(card, text=short_path(motor.place(kind)), font=(theme.FONT, 9), background=theme.CARD, foreground=theme.MUTED)
            folder.pack(anchor="w", pady=(0, p(3)))
            theme.tooltip(folder, str(motor.place(kind)))
        missing = [name for name in motor.PLACES.values() if name and not Path(name).is_dir()]
        if missing or reels_places.same(*motor.PLACES.values()):
            self.small(card, f"Não achei {missing[0]}. Enquanto isso, salvo em Downloads." if missing else
                       "A pasta é a mesma, então separei em Vídeos e Fotos dentro dela.")
        self.switch(card, "Uma pasta para cada jogo", "por_jogo",
                    tip="O vídeo vai para uma pasta com o nome do jogo ou programa que você estava usando")
        self.choose(card, "Avisar quando passar de", "aviso_espaco", SPACES, "Conta só os vídeos do Foco. Ele só avisa, nunca apaga",
                    after=self.space_changed)
        self.space_text = tk.StringVar(master=self.window, value="Vendo quanto os vídeos ocupam…")
        self.small(card, variable=self.space_text)
        self.space_changed()
        card = self.box(page, "Aparência")
        self.values["destaque"] = reels_prefs.get(ROOT, "destaque")
        self.choose(card, "Cor dos botões", "destaque", theme.ACCENTS, "Vale aqui e no Reels Studio", self.accent_changed)
        card = self.box(page, f"Versão {reels_versao.VERSION}")
        self.version_text = tk.StringVar(master=self.window, value="O Foco avisa quando sair outra.")
        ttk.Button(card, text="Procurar", style="Compact.TButton", command=self.search_update).pack(side="right")
        self.small(card, variable=self.version_text)
        ttk.Button(page, text="Voltar tudo ao padrão", style="Bg.TButton", command=self.factory).pack(anchor="w")

    def space_changed(self) -> None:
        self.space_told = 0
        Thread(target=lambda: self.events.put(("ocupado", motor.used())), daemon=True).start()

    def space_note(self) -> str:
        """Aviso quando os vídeos passam do tamanho escolhido. De novo só depois de crescer mais 10%."""
        limit = self.values["aviso_espaco"] << 30
        if not limit:
            return ""
        now = motor.used()
        if now <= limit or now < self.space_told * 1.1:
            return ""
        self.space_told = now
        return f"Seus vídeos já ocupam {size_text(now)}. Apague os que não quer mais."

    def video_place(self, seconds: float, source: motor.Source | None = None) -> Path | None:
        """A pasta do jogo, ou None para a de sempre."""
        if not self.values["por_jogo"]:
            return None
        name = foco_programa.name(source.hwnd) if source is not None and source.kind == "janela" else ""
        name = name or self.seen.most(seconds)
        return motor.place() / name if name else None

    def accent_changed(self) -> None:
        reels_prefs.put(ROOT, "destaque", self.values["destaque"])
        theme.set_accent(self.window, self.values["destaque"])
        self.adjust()

    def factory(self) -> None:
        if not messagebox.askyesno("Foco", "Voltar todos os ajustes ao padrão?\n\nSuas gravações e fotos ficam.", default="no", parent=self.window):
            return
        self.values.update({**DEFAULTS, "texto": self.values["texto"], "qualidade": motor.best_quality(), "destaque": "vermelho"})
        self.keep()
        self.use_places()
        self.accent_changed()
        self.start_keys()
        self.replay_changed()
        self.startup_changed()

    # ---------- teclas ----------
    def start_keys(self) -> None:
        if self.keys is not None:
            self.keys.stop()
            self.keys = Hotkeys(self.events, {number: self.values[f"tecla_{name}"] for name, (number, _text, _plain) in KEYS.items()})
            self.keys.ready.wait(1)

    def keys_wait(self, on: bool) -> None:
        """Enquanto a pessoa escolhe, as teclas de agora não podem começar uma gravação."""
        if self.keys is None:
            return
        if on:
            self.keys.stop()
        elif not self.keys.is_alive():
            self.start_keys()

    def key_note(self, key: str) -> str:
        return "" if reels_keys.exclusive(key) else "Ela vale em qualquer programa, até quando você estiver escrevendo ou jogando."

    def key_off(self, name: str) -> None:
        self.set_key(name, "")
        self.start_keys()
        self.adjust()

    def set_key(self, name: str, key: str) -> str:
        if key:
            problem = "Alt+F4 fecha os programas. Escolha outra." if key == "Alt+F4" else ""
            other = next((text for item, (_number, text, _plain) in KEYS.items() if item != name and self.values[f"tecla_{item}"] == key), None)
            if other:
                problem = f"{key} já serve para “{other}”. Escolha outra."
            if problem:
                return problem
        self.values[f"tecla_{name}"] = key
        self.keep()
        return ""

    def keys_back(self) -> None:
        self.values.update({key: value for key, value in DEFAULTS.items() if key.startswith("tecla_")})
        self.keep()
        self.start_keys()
        self.adjust()

    # ---------- salvar os últimos minutos ----------
    def startup_changed(self) -> None:
        if not start_with_windows(self.values["iniciar"] and self.values["replay"]) and self.values["iniciar"]:
            self.values["iniciar"] = False
            self.keep()
            messagebox.showinfo("Foco", "O Windows não deixou ligar isso neste computador.", parent=self.window)
            self.adjust()

    def start_hidden(self, tries: int = 20) -> None:
        """Ao ligar o computador a barra do Windows pode demorar a aparecer: insiste por um minuto."""
        self.tray_failed = False
        self.watch_tray()
        if self.tray is None and self.window.state() == "withdrawn":
            if tries:
                self.window.after(3000, lambda: self.start_hidden(tries - 1))
            else:
                self.window.iconify()

    def replay_switched(self) -> None:
        self.replay_wait = 0.0
        self.startup_changed()
        if self.showing == "inicio":
            self.replay_changed_here()
            self.say(self.hint())

    def replay_changed(self) -> None:
        self.end_replay()  # começa de novo com o tamanho novo
        self.replay_wait = 0.0

    def replay_changed_here(self) -> None:
        for child in self.replay_place.winfo_children():
            child.destroy()
        self.replay_place.configure(height=1)
        if self.values["replay"]:
            row = tk.Frame(self.replay_place, background=theme.CARD)
            row.pack(fill="x", pady=(self.p(2), self.p(4)))
            ttk.Button(row, text="Salvar agora", style="Compact.TButton", command=self.save_replay).pack(side="right")
            box = self.picker(row, "replay_tempo", MINUTES, 13, self.replay_changed)
            box.pack(side="left", padx=(self.p(30), 0))
            theme.tooltip(box, "Quanto tempo guardar e salvar")
        self.settle()

    def watch_replay(self) -> None:
        """Liga, desliga e religa a gravação de fundo. Durante uma gravação normal ela para, para não pesar duas vezes."""
        if self.replay is not None and not self.replay.thread.is_alive():
            error = self.replay.error or self.replay.note
            self.end_replay()
            self.replay_wait = time.monotonic() + 30  # tela bloqueada, por exemplo: tenta de novo depois
            if error and self.replay_error != error:
                self.replay_error = error
                self.say(error, error=True)
                if self.window.state() != "normal":
                    self.toast(error)
        wanted = self.values["replay"] and self.recorder is None and self.counter is None
        if not wanted:
            self.end_replay()
        elif self.replay is None and not self.replay_starting and time.monotonic() >= self.replay_wait:
            self.replay_starting = True
            options, keep = self.options(), self.values["replay_tempo"]

            def work() -> None:
                try:
                    import foco_replay
                    if not self.replay_clean:
                        self.replay_clean = True
                        foco_replay.sweep_leftovers(ROOT)
                    self.events.put(("replay", foco_replay.Replay(ROOT, motor.monitors()[0], options, keep)))
                except Exception as exc:
                    self.events.put(("replay", str(exc) if isinstance(exc, motor.FocoError) else "Não consegui guardar os últimos minutos agora."))

            Thread(target=work, daemon=True).start()

    def end_replay(self, wait: bool = False) -> None:
        """Para e apaga o que estava guardado, depois de terminar um salvamento em andamento."""
        old, self.replay = self.replay, None
        if old is None:
            return

        def work() -> None:
            with self.replay_lock:
                old.stop()
                old.thread.join(12)
                shutil.rmtree(old.folder, ignore_errors=True)

        worker = Thread(target=work, daemon=not wait)
        worker.start()
        if wait:
            worker.join(15)

    def save_replay(self) -> None:
        if self.recorder is not None:
            self.toast("Você já está gravando. Pare a gravação para salvar.")
            return
        if self.replay is None:
            self.toast("Ainda não tem nada guardado. Espere um pouquinho." if self.values["replay"] else
                       "Ligue “Guardar os últimos minutos” no Foco primeiro.")
            return
        if self.replay_saving:
            return
        self.replay_saving, replay, seconds = True, self.replay, self.values["replay_tempo"]
        self.toast("Salvando…")
        where = self.video_place(seconds)

        def work() -> None:
            try:
                with self.replay_lock:
                    folder = replay.take(seconds)
                result = motor.finish(ROOT, folder, target=where)
                text = f"Salvei! Vídeo de {motor.clock(result.seconds)} em {result.path.parent}"
                self.events.put(("replay_salvo", ("\n".join(part for part in (text, self.space_note()) if part), False, result.path)))
            except Exception as exc:
                if not isinstance(exc, motor.FocoError):
                    (ROOT / "foco_erro.log").write_text(traceback.format_exc(), encoding="utf-8")
                self.events.put(("replay_salvo", (str(exc) if isinstance(exc, motor.FocoError) else "Não consegui salvar. Tente de novo.", True, None)))

        Thread(target=work, daemon=True).start()

    def toast(self, text: str, button: tuple | None = None) -> None:
        """Aviso que some sozinho e não tira a pessoa do jogo nem do programa."""
        if self.note_box is not None:
            self.note_box.destroy()
        p = self.p
        box = self.note_box = tk.Toplevel(self.window, background=theme.EDGE)
        box.withdraw()
        box.overrideredirect(True)
        box.attributes("-topmost", True)
        tk.Label(box, text=text, font=theme.BODY, background=theme.CARD, foreground=theme.TEXT, padx=p(16), pady=p(12), wraplength=p(320),
                 justify="left").pack(padx=1, pady=(1, 0 if button else 1))
        if button:
            row = tk.Frame(box, background=theme.CARD, padx=p(16))
            row.pack(fill="x", padx=1, pady=(0, 1))
            ttk.Button(row, text=button[0], style="Outline.TButton", command=lambda: (box.destroy(), button[1]())).pack(anchor="w", pady=(0, p(12)))
        box.update_idletasks()
        x, y, width, height = motor.monitors()[0].rect
        box.geometry(f"{x + width - box.winfo_reqwidth() - p(20):+d}{y + p(20):+d}")
        window = handle(box)
        user32.SetWindowLongW(window, -20, user32.GetWindowLongW(window, -20) | 0x08000080)  # sem foco e fora do Alt+Tab
        private(box)
        user32.ShowWindow(ctypes.c_void_p(window), 4)  # mostra sem ativar
        box.deiconify()

        def gone() -> None:
            if self.note_box is box:
                self.note_box = None
            if box.winfo_exists():
                box.destroy()

        self.window.after(9000 if button else 3500, gone)

    def use_places(self) -> None:
        motor.PLACES.update(videos=self.values["pasta_videos"], fotos=self.values["pasta_fotos"])

    def change_place(self, kind: str) -> None:
        name = filedialog.askdirectory(parent=self.window, mustexist=True, initialdir=str(motor.place(kind)),
                                       title="Onde salvar os vídeos" if kind == "videos" else "Onde salvar as fotos")
        if not name:
            return
        try:  # confere agora, e não depois de gravar
            with tempfile.TemporaryFile(dir=name):
                pass
        except OSError:
            messagebox.showinfo("Foco", "Não consigo salvar nessa pasta. Escolha outra.", parent=self.window)
            return
        self.set_place(kind, str(Path(name)))

    def set_place(self, kind: str, folder: str) -> None:
        self.values[f"pasta_{kind}"] = folder
        self.use_places()
        self.keep()
        self.adjust()

    # ---------- texto para ler ----------
    def has_text(self) -> bool:
        return bool(self.values["texto_ligado"] and self.values["texto"].strip())

    def write_text(self) -> None:
        p = self.p
        page = self.new_page("Texto para ler", back=self.home)
        self.showing = "texto"
        page, other = self.columns(page)
        card = theme.Card(page, padx=12, pady=12)
        card.pack(fill="x", pady=(0, p(8)))
        theme.autowrap(tk.Label(card.body, text="Cole ou escreva o que você vai falar. O texto sobe sozinho no alto da tela enquanto você grava.",
                                font=theme.BODY, background=theme.CARD, foreground=theme.MUTED, justify="left", anchor="w", width=1)).pack(fill="x", pady=(0, p(8)))
        holder = tk.Frame(card.body, background=theme.INPUT)
        holder.pack(fill="x")
        box = tk.Text(holder, height=9, width=10, wrap="word", font=theme.BODY, undo=True)
        theme.text_widget(box)
        box.configure(padx=p(8), pady=p(6))
        bar = ttk.Scrollbar(holder, orient="vertical", command=box.yview)
        box.configure(yscrollcommand=theme.autoscroll(bar, box))
        bar.pack(side="right", fill="y")
        box.pack(side="left", fill="both", expand=True)
        box.insert("1.0", self.values["texto"])
        box.edit_reset()
        box.edit_modified(False)
        length = tk.StringVar()

        def count() -> None:
            words = len(self.values["texto"].split())
            seconds = round(words * 60 / self.values["texto_ritmo"])
            length.set("" if not words else f"Leva mais ou menos {seconds} segundos para ler." if seconds < 90 else
                       f"Leva mais ou menos {round(seconds / 60)} minutos para ler.")
            look.configure(state="normal" if words else "disabled")

        def changed(_event) -> None:
            if box.edit_modified():
                box.edit_modified(False)
                self.values["texto"] = box.get("1.0", "end-1c")
                self.close_text()
                count()

        box.bind("<<Modified>>", changed)
        box.bind("<Destroy>", lambda _event: self.keep())
        tk.Label(card.body, textvariable=length, font=(theme.FONT, 9), background=theme.CARD, foreground=theme.MUTED).pack(anchor="w", pady=(p(6), 0))
        card = theme.Card(other, padx=14, pady=9)
        card.pack(fill="x", pady=(0, p(8)))

        def again() -> None:
            count()
            self.close_text()

        self.switch(card.body, "Mostrar enquanto eu gravo", "texto_ligado")
        pace = self.values["texto_ritmo"]
        near = min(PACES, key=lambda key: abs(key - pace))
        self.choose(card.body, "Velocidade", "texto_ritmo", {pace if key == near else key: text for key, text in PACES.items()},
                    "Também dá para mudar durante a gravação", again)
        self.choose(card.body, "Tamanho da letra", "texto_letra", LETTERS, "", again)
        look = ttk.Button(other, text="Ver como fica", style="Bg.TButton", command=self.try_text)
        look.pack(fill="x")
        theme.autowrap(tk.Label(other, text="Só você vê. O texto não sai no vídeo.", font=(theme.FONT, 9), background=theme.BG,
                                foreground=theme.MUTED, justify="center")).pack(fill="x", pady=(p(8), 0))
        count()
        box.focus_set()
        self.settle()

    def open_text(self, recorder) -> None:
        import foco_texto

        def closed() -> None:
            self.reader = None
            if self.bar is not None and self.has_text():
                self.bar.read.set(chosen=False)

        self.reader = foco_texto.Reader(self, recorder, private, round_window, closed)

    def close_text(self) -> None:
        if self.reader is not None:
            self.reader.close()

    def try_text(self) -> None:
        if self.reader is not None:
            self.close_text()
        else:
            self.open_text(None)
            self.reader.begin()

    def toggle_text(self) -> None:
        if self.reader is not None:
            self.close_text()
        elif self.recorder is not None:
            self.open_text(self.recorder)
            self.show_text()

    def show_text(self) -> None:
        """Mostra o texto; se o Windows não conseguir esconder ele do vídeo, melhor não mostrar."""
        if not self.reader.hidden and self.recorder.source.kind != "janela":
            self.close_text()
            return
        self.reader.begin()
        self.bar.read.set(chosen=True)
        self.bar.below(self.reader)

    def text_allowed(self, source) -> bool:
        """Confere antes de gravar se o texto pode ficar fora do vídeo."""
        if not self.has_text() or source.kind == "janela":
            return True
        probe = tk.Toplevel(self.window)
        probe.withdraw()
        hidden = private(probe)
        probe.destroy()
        return hidden or messagebox.askyesno(
            "Foco", "Este Windows não consegue esconder o texto do vídeo.\n\nQuer gravar sem mostrar o texto?", parent=self.window)

    # ---------- gravações que não terminaram ----------
    def show_pending(self) -> None:
        for child in self.recover_place.winfo_children():
            child.destroy()
        self.recover_place.configure(height=1)
        self.update_card()
        if not self.pending:
            return
        p = self.p
        when = datetime.fromtimestamp(self.pending[-1][1])
        card = theme.Card(self.recover_place, padx=14, pady=10)
        card.pack(fill="x", pady=(0, p(8)))
        theme.autowrap(tk.Label(card.body, text=f"Uma gravação de {when:%d/%m às %H:%M} parou no meio. Ela está guardada.", justify="left",
                                font=theme.BODY, background=theme.CARD, foreground=theme.TEXT, anchor="w")).pack(fill="x")
        row = tk.Frame(card.body, background=theme.CARD)
        row.pack(fill="x", pady=(p(8), 0))
        ttk.Button(row, text="Salvar o vídeo", style="Outline.TButton", command=self.recover).pack(side="left")
        ttk.Button(row, text="Apagar", style="Compact.TButton", command=self.forget).pack(side="left", padx=p(8))

    def update_card(self) -> None:
        if self.updates is None or self.updates.info is None:
            return
        p = self.p
        card = theme.Card(self.recover_place, padx=14, pady=8)
        card.pack(fill="x", pady=(0, p(8)))
        text = tk.StringVar(master=self.window, value="Atualizar")
        ttk.Button(card.body, textvariable=text, style="Outline.TButton", command=lambda: self.update_now(text)).pack(side="right")
        tk.Label(card.body, text=f"Saiu a versão {self.updates.info['version']}", font=theme.BODY, background=theme.CARD,
                 foreground=theme.TEXT).pack(side="left")

    def update_now(self, text: tk.StringVar) -> None:
        if self.recorder is None and self.counter is None and not self.busy and not self.replay_saving:
            self.updates.start(text.set, self.quit)

    def show_update(self, info: dict) -> None:
        if self.showing == "inicio" and self.recorder is None:
            self.show_pending()
            self.settle()
        if self.window.state() != "normal" and self.recorder is None:
            self.toast(f"Saiu a versão {info['version']} do Foco. Abra ele para atualizar.")

    def search_update(self) -> None:
        if self.updates is not None:
            self.updates.search(self.version_text.set)

    def recover(self) -> None:
        folder, _when = self.pending.pop()
        self.save(folder)

    def forget(self) -> None:
        if messagebox.askyesno("Foco", "Apagar essa gravação? Depois não dá para ter ela de volta.", parent=self.window, default="no"):
            folder, _when = self.pending.pop()
            motor.discard(ROOT, folder)
            self.show_pending()
            self.settle()

    # ---------- gravar ----------
    def source(self) -> motor.Source:
        kind = self.kind.get()
        if kind == "area":
            if not self.values["area"]:
                raise motor.FocoError("Primeiro clique em Marcar a parte da tela.")
            return motor.area(tuple(self.values["area"]))
        if kind == "tela" and self.pick_box is None:
            self.screens = motor.monitors()
            return self.screens[0]
        items = self.apps if kind == "janela" else self.screens
        place = self.pick_box.current()
        if not 0 <= place < len(items):
            raise motor.FocoError("Escolha na lista o programa que quer gravar.")
        if kind == "janela" and not user32.IsWindow(items[place].hwnd):
            self.fill_windows()
            raise motor.FocoError("Esse programa foi fechado. Escolha outro na lista.")
        return items[place]

    def options(self) -> motor.Options:
        values = self.values
        return motor.Options(fps=values["fps"], cursor=values["cursor"], system=values["sistema"],
                             mic=values["mic_codigo"] if values["mic"] else "", zoom=values["zoom"], clicks=values["cliques"],
                             quality=values["qualidade"], size=values["tamanho"], keys=values["teclas"],
                             camera=values["camera_codigo"] if values["camera"] and self.cameras else "",
                             camera_size=values["camera_tamanho"], camera_shape=values["camera_forma"], camera_mirror=values["camera_espelho"],
                             camera_x=values["camera_x"], camera_y=values["camera_y"], click_color=values["clique_cor"], split=values["separar_som"],
                             click_size={"pequeno": 0.65, "medio": 1.0, "grande": 1.6}[values["clique_tamanho"]],
                             zoom_power={"fraco": 0.5, "medio": 1.0, "forte": 1.6}[values["zoom_forca"]])

    def draw_area(self) -> None:
        self.window.withdraw()
        self.window.after(200, lambda: AreaPicker(self, self.values["formato"], self.area_done))

    def area_done(self, rect) -> None:
        if rect:
            self.values["area"] = [int(part) for part in rect]
        self.kind_changed()
        self.window.deiconify()
        self.window.lift()

    def begin(self) -> None:
        if self.recorder or self.counter or self.busy or self.showing != "inicio":
            return
        try:
            source = self.source()
        except motor.FocoError as exc:
            self.say(str(exc), error=True)
            return
        if not self.text_allowed(source):
            return
        self.window.withdraw()
        self.listen(False)
        self.watch_camera(False)
        if source.hwnd:
            if user32.IsIconic(source.hwnd):
                user32.ShowWindow(source.hwnd, 9)
            user32.SetForegroundWindow(source.hwnd)
        self.count_down(source, self.values["contagem"])

    def count_down(self, source, left: int) -> None:
        if left <= 0:
            if self.counter is not None:
                self.counter.destroy()
                self.counter = None
            self.record(source)
            return
        if self.counter is None:
            panel = self.counter = tk.Toplevel(self.window, background=theme.CARD)
            panel.overrideredirect(True)
            panel.attributes("-topmost", True, "-alpha", 0.94)
            self.number = tk.StringVar()
            size = theme.px(panel, 190)
            line = theme.px(panel, 6)
            ring = theme.photo(panel, theme.flatten(theme.rounded(size, size, size // 2, theme.CARD, theme.ACCENT, line), theme.ACCENT))
            back = tk.Label(panel, image=ring, borderwidth=0)
            back.image = ring
            back.place(x=0, y=0)
            tk.Label(panel, textvariable=self.number, font=(theme.FONT, 60, "bold"), background=theme.CARD,
                     foreground=theme.TEXT, pady=0).place(relx=0.5, rely=0.44, anchor="center")
            tk.Label(panel, text="Clique para desistir", font=(theme.FONT, 9), background=theme.CARD,
                     foreground=theme.MUTED).place(relx=0.5, rely=0.8, anchor="center")
            x, y, width, height = source.rect
            panel.geometry(f"{size}x{size}{x + (width - size) // 2:+d}{y + (height - size) // 2:+d}")
            for widget in (panel, *panel.winfo_children()):
                widget.bind("<Button-1>", lambda _event: self.cancel_count())
            round_window(panel, size)
            private(panel)
        self.number.set(str(left))
        self.tick = self.window.after(1000, lambda: self.count_down(source, left - 1))

    def cancel_count(self) -> None:
        if self.counter is not None:
            self.window.after_cancel(self.tick)
            self.counter.destroy()
            self.counter = None
            self.window.deiconify()
            self.say("Tudo bem, não gravei nada.")

    def record(self, source) -> None:
        options = self.options()
        try:
            if options.camera:
                import foco_telas
                self.recorder = motor.Recorder(ROOT, source, options, camera_side=foco_telas.camera_side(source, options.camera_size))
            else:
                self.recorder = motor.Recorder(ROOT, source, options)
        except (motor.FocoError, OSError) as exc:
            self.window.deiconify()
            self.say(str(exc) if isinstance(exc, motor.FocoError) else "Não consegui começar. Veja se o computador tem espaço livre e tente de novo.", error=True)
            return
        self.bar = Bar(self, self.recorder)
        if options.camera:
            self.bubble = foco_telas.Bubble(self, self.recorder, private, round_window)
        if self.has_text():
            self.open_text(self.recorder)
            self.show_text()
        if source.kind != "janela" and self.values["moldura"]:
            self.border = Border(self, source.rect, inside=source.kind == "tela")

    def toggle_pause(self) -> None:
        if self.recorder is not None:
            self.recorder.resume() if self.recorder.state == "pausado" else self.recorder.pause()

    def toggle_drawing(self) -> None:
        if self.board is not None:
            self.board.close()
        elif self.recorder is not None and self.recorder.state in ("gravando", "pausado"):
            import foco_telas

            def closed() -> None:
                self.board = None
                if self.bar is not None:
                    self.bar.draw.set(chosen=False, name="caneta")

            self.board = foco_telas.Board(self, self.recorder, self.bar, handle, private, round_window, closed)
            self.bar.draw.set(chosen=True, name="fechar")

    def stop_recording(self) -> None:
        if self.recorder is not None:
            self.recorder.stop()

    def recorded(self) -> None:
        recorder, self.recorder = self.recorder, None
        if self.border is not None:
            self.border.close()
        if self.board is not None:
            self.board.close()
        if recorder.notes is not None:
            recorder.notes.close()
        self.close_text()
        if self.bubble is not None:
            self.bubble.destroy()
        self.bar.destroy()
        self.bar = self.border = self.bubble = None
        if recorder.state == "erro":
            self.window.deiconify()
            self.say(recorder.error, error=True)
            return
        self.save(recorder.folder, recorder.error or recorder.note, self.video_place(recorder.elapsed(), recorder.source))

    # ---------- salvar e resultado ----------
    def waiting(self, text: str) -> None:
        """Tela de espera, com a barra de progresso."""
        p = self.p
        page = self.new_page()
        self.showing = self.busy = "salvando"
        card = theme.Card(page, padx=18, pady=18)
        card.pack(fill="x")
        self.step = tk.StringVar(value=text)
        tk.Label(card.body, textvariable=self.step, font=theme.SUBTITLE, background=theme.CARD, foreground=theme.TEXT).pack(anchor="w")
        self.progress = ttk.Progressbar(card.body, maximum=1.0)
        self.progress.pack(fill="x", pady=(p(12), p(10)))
        tk.Label(card.body, text="Não feche o Foco até terminar.", font=theme.BODY, background=theme.CARD,
                 foreground=theme.MUTED).pack(anchor="w")
        self.settle()
        self.window.deiconify()

    def save(self, folder: Path, note: str = "", where: Path | None = None) -> None:
        self.waiting("Salvando o vídeo…")
        self.note = note

        def work() -> None:
            try:
                result = motor.finish(ROOT, folder, lambda part, text: self.events.put(("andou", (part, text))), target=where)
                self.events.put(("salvo", (result, motor.thumbnail(ROOT, result.path, result.seconds / 2), self.latest(result.path))))
                full = self.space_note()
                if full:
                    self.events.put(("espaco", full))
            except motor.FocoError as exc:
                self.events.put(("falhou", str(exc)))
            except Exception:
                (ROOT / "foco_erro.log").write_text(traceback.format_exc(), encoding="utf-8")
                self.events.put(("falhou", "Não consegui salvar agora, mas a gravação está guardada. Clique em Salvar o vídeo para tentar de novo."))

        Thread(target=work, daemon=True).start()

    # ---------- cortar e salvar de outro jeito ----------
    def cut(self) -> None:
        import foco_telas
        if not self.result.path.is_file():
            self.launch(lambda: os.stat(self.result.path))
            return
        page = self.new_page("Cortar", back=self.show_again)
        self.showing = "cortar"
        self.cutter = foco_telas.Cutter(self, page, ROOT, self.result.path, self.result.seconds, self.events, self.save_cut)
        self.settle()

    def sounds(self) -> None:
        """O volume do jogo e da voz, cada um no seu. Os sons separados continuam no vídeo, para mudar de novo depois."""
        p, page = self.p, self.new_page("Volume", back=self.show_again)
        self.showing = "outro"
        card = self.box(page)
        levels = {}
        for key, name in (("jogo", "Som do jogo"), ("voz", "Minha voz")):
            level, text = tk.DoubleVar(master=self.window, value=100), tk.StringVar(master=self.window, value=f"{name}: 100%")
            tk.Label(card, textvariable=text, font=theme.BODY, background=theme.CARD, foreground=theme.TEXT).pack(anchor="w", pady=(p(4), 0))
            ttk.Scale(card, from_=0, to=300, variable=level, command=lambda _value, level=level, text=text, name=name:
                      text.set(f"{name}: {round(level.get() / 5) * 5}%")).pack(fill="x", pady=(p(4), p(8)))
            levels[key] = level
        self.small(card, "100% é como foi gravado. Dá para mudar de novo quando quiser.")
        ttk.Button(page, text="Salvar", style="Bg.Primary.TButton",
                   command=lambda: self.save_sounds(*(round(levels[key].get() / 5) * 5 for key in ("jogo", "voz")))).pack(fill="x")
        self.settle()

    def save_sounds(self, game: int, voice: int) -> None:
        import foco_mistura
        path = self.result.path
        self.waiting("Mudando o som…")

        def work() -> None:
            made = None
            try:
                made = foco_mistura.prepare(ROOT, path, game, voice)
                good = foco_mistura.swap(made, path)
                self.events.put(("som_pronto", "" if good else "O vídeo está aberto em outro programa. Feche e tente de novo."))
            except (motor.FocoError, OSError, subprocess.SubprocessError):
                self.events.put(("som_pronto", "Não consegui mudar o som. O vídeo continua como estava."))
            finally:
                if made is not None:
                    made.unlink(missing_ok=True)

        Thread(target=work, daemon=True).start()

    def sound_done(self, problem: str) -> None:
        self.busy = ""
        self.show_again()
        if problem:
            messagebox.showinfo("Foco", problem, parent=self.window)

    def save_choices(self, parent) -> None:
        """Qualidade e tamanho, perguntados na hora de salvar."""
        self.choose(parent, "Qualidade", "salvar_qualidade", SAVE_QUALITIES)
        self.choose(parent, "Tamanho", "salvar_tamanho", SAVE_SIZES)

    def save_cut(self, start: float, end: float) -> None:
        self.save_video("Cortando o vídeo…", start=start, end=end)

    def save_video(self, text: str, **part) -> None:
        quality, size, source = self.values["salvar_qualidade"], self.values["salvar_tamanho"], self.result.path

        def action(report):
            import foco_salvar
            result = foco_salvar.video(ROOT, source, report, quality=quality, size=size, **part)
            return result, motor.thumbnail(ROOT, result.path, result.seconds / 2), self.latest(result.path)

        def done(made) -> None:
            self.note = ""
            self.show_result(*made)

        self.convert(text, action, done)

    def other_ways(self) -> None:
        p = self.p
        page = self.new_page("Salvar de outro jeito", back=self.show_again)
        self.showing = "outro"
        import foco_salvar
        row = tk.Frame(page, background=theme.BG)
        row.pack(fill="x", pady=(0, p(8)))
        chosen = tk.StringVar(value=self.values["salvar_como"])
        self.format_tiles = [chosen]
        place = tk.Frame(page, background=theme.BG)
        place.pack(fill="x")

        def changed() -> None:
            kind = self.values["salvar_como"] = chosen.get()
            self.keep()
            for child in place.winfo_children():
                child.destroy()
            card = theme.Card(place, padx=14, pady=11)
            card.pack(fill="x", pady=(0, p(8)))
            text = {"video": "Outro vídeo, com a qualidade e o tamanho que você escolher.",
                    "som": "Só o que se ouve, para escutar ou usar em outro vídeo.",
                    "gif": "Uma imagem que se mexe, sem som, boa para mandar em conversa."}[kind]
            if kind == "gif" and self.result.seconds > foco_salvar.GIF_LONGEST:
                text += " Vão os primeiros 15 segundos. Para escolher outra parte, corte o vídeo antes."
            theme.autowrap(tk.Label(card.body, text=text, font=theme.BODY, background=theme.CARD, foreground=theme.MUTED, justify="left",
                                    anchor="w", width=1)).pack(fill="x", pady=(0, p(6)))
            if kind == "video":
                self.save_choices(card.body)
            else:
                self.choose(card.body, "Qualidade", "salvar_qualidade", SAVE_QUALITIES)
                if kind == "gif":
                    self.choose(card.body, "Tamanho", "gif_tamanho", GIF_SIZES)
            ttk.Button(place, text=f"Salvar {FORMATS[kind][1]}", style="Bg.Primary.TButton", command=self.save_as).pack(fill="x")
            self.settle()

        for column, (key, picture) in enumerate((("video", "continuar"), ("som", "som"), ("gif", "foto"))):
            row.columnconfigure(column, weight=1, uniform="tipo")
            pictures = [desenho.icon(row, picture, 26, color, back) for color, back in (
                (theme.MUTED, theme.RAISED), (theme.TEXT, theme.ACCENT_SOFT), (theme.TEXT, theme.HOVER))]
            tile = ttk.Radiobutton(row, text=FORMATS[key][0], value=key, variable=chosen, style="Foco.Tile.TRadiobutton", compound="top",
                                   image=(pictures[0], "selected", pictures[1], "active", pictures[2]), command=changed)
            tile.grid(row=0, column=column, sticky="ew", padx=(0 if not column else p(8), 0))
            self.format_tiles.append(pictures)
        changed()

    def save_as(self) -> None:
        import foco_salvar
        kind, quality, source = self.values["salvar_como"], self.values["salvar_qualidade"], self.result.path
        if kind == "video":
            self.save_video("Salvando o vídeo…")
        elif kind == "som":
            self.convert("Salvando o som…", lambda report: foco_salvar.only_sound(ROOT, source, report, quality=quality), self.converted)
        else:
            size = self.values["gif_tamanho"]
            self.convert("Salvando a animação…", lambda report: foco_salvar.gif(ROOT, source, report, quality=quality, size=size), self.converted)

    def converted(self, path: Path) -> None:
        self.show_again()
        subprocess.Popen(f'explorer.exe /select,"{path}"')

    def convert(self, text: str, action, done) -> None:
        """Faz um trabalho demorado com a barra de progresso; se der errado, volta para o vídeo e explica."""
        if self.busy:
            return
        self.waiting(text)

        def work() -> None:
            try:
                made = action(lambda part: self.events.put(("andou", (part, text))))
                self.events.put(("feito", lambda: done(made)))
            except motor.FocoError as exc:
                self.events.put(("feito", lambda problem=str(exc): self.show_again(problem)))
            except Exception:
                (ROOT / "foco_erro.log").write_text(traceback.format_exc(), encoding="utf-8")
                self.events.put(("feito", lambda: self.show_again("Não consegui salvar. O vídeo original continua guardado. Tente de novo.")))

        Thread(target=work, daemon=True).start()

    def show_again(self, problem: str = "") -> None:
        self.busy = ""
        self.show_result(self.result, self.picture, self.recent)
        if problem:
            messagebox.showinfo("Foco", problem, parent=self.window)

    @staticmethod
    def latest(skip: Path) -> list[tuple[Path, str]]:
        """As três gravações anteriores."""
        found = []
        for path, moment in motor.recordings(4):
            if path != skip and len(found) < 3:
                when = datetime.fromtimestamp(moment)
                day = "Hoje" if when.date() == datetime.now().date() else f"Dia {when:%d/%m}"
                found.append((path, f"{day} às {when:%H:%M}"))
        return found

    def show_result(self, result: motor.Result, picture, recent) -> None:
        p = self.p
        self.busy, self.result, self.recent, self.picture = "", result, recent, picture
        page = self.new_page("Pronto", back=self.back)
        self.showing = "resultado"
        self.tool("lixeira", "Apagar este vídeo", self.erase)
        page, other = self.columns(page)
        card = theme.Card(page, padx=12, pady=12)
        card.pack(fill="x", pady=(0, p(10)))
        wide, high = p(334), p(188)
        frame = Image.new("RGBA", (wide, high), theme.INPUT)
        if picture is not None:
            picture = picture.copy()
            picture.thumbnail((wide, high), Image.LANCZOS)
            frame.paste(picture, ((wide - picture.width) // 2, (high - picture.height) // 2))
        pen = ImageDraw.Draw(frame)
        text = motor.clock(result.seconds)
        font = ImageFont.truetype("segoeuib.ttf", p(13))
        size = pen.textlength(text, font=font)
        pen.rounded_rectangle((wide - size - p(20), high - p(30), wide - p(8), high - p(8)), p(6), fill="#111114")
        pen.text((wide - p(14), high - p(19)), text, font=font, fill="#ffffff", anchor="rm")
        self.thumb = theme.photo(card.body, frame)
        view = tk.Label(card.body, image=self.thumb, background=theme.CARD, borderwidth=0, cursor="hand2")
        view.pack()
        view.bind("<Button-1>", lambda _event: self.watch())
        theme.tooltip(view, "Ver vídeo")
        lines = [(self.note, False)] if self.note else []
        lines += [(check.text, False) for check in result.checks if not check.ok]
        if "câmera" in self.note:  # o aviso já explicou
            lines = [(text, good) for text, good in lines if not text.startswith("Sua câmera")]
        if len(result.checks) == 1:  # vídeo salvo de novo
            lines = [(result.checks[0].text, result.ok)]
        elif result.ok:
            quiet = next((check.text for check in result.checks if "Nada tocou" in check.text), "")
            lines.append((quiet or ("Conferi o vídeo: imagem e som certos." if options_sound(result) else "Conferi o vídeo: a imagem está certa."), True))
        for text, good in lines:
            row = tk.Frame(card.body, background=theme.CARD)
            row.pack(fill="x", pady=(p(8), 0))
            tk.Label(row, text="✓" if good else "!", width=2, font=theme.BOLD, background=theme.CARD,
                     foreground=theme.GOOD if good else theme.ERROR).pack(side="left", anchor="n")
            theme.autowrap(tk.Label(row, text=text, font=theme.BODY, background=theme.CARD, foreground=theme.TEXT, anchor="w",
                                    justify="left")).pack(side="left", fill="x", expand=True)
        ttk.Button(other, text="Abrir no Reels Studio", style="Bg.Primary.TButton", command=self.open_studio).pack(fill="x", pady=(0, p(8)))
        if self.values["separar_som"] and result.path.suffix.lower() == ".mp4":
            import foco_mistura
            if foco_mistura.has(ROOT, result.path):
                ttk.Button(other, text="Volume do jogo e da voz", style="Bg.TButton", command=self.sounds).pack(fill="x", pady=(0, p(8)))
        for buttons in ((("Ver vídeo", self.watch, ""), ("Cortar", self.cut, "Tirar o começo e o fim"), ("Abrir pasta", self.open_folder, "")),
                        (("Salvar de outro jeito", self.other_ways, "Só o som, ou uma imagem que se mexe"), ("Gravar outra", self.back, ""))):
            row = tk.Frame(other, background=theme.BG)
            row.pack(fill="x", pady=(0, p(8)))
            for column, (text, action, tip) in enumerate(buttons):
                row.columnconfigure(column, weight=1, uniform="fim" if len(buttons) == 3 else "")
                button = ttk.Button(row, text=text, style="Bg.TButton", command=action)
                button.grid(row=0, column=column, sticky="ew", padx=(0 if not column else p(8), 0))
                if tip:
                    theme.tooltip(button, tip)
        if recent:
            tk.Label(other, text="Outros vídeos gravados", font=theme.BOLD, background=theme.BG, foreground=theme.MUTED).pack(
                anchor="w", pady=(p(4), p(4)))
            card = theme.Card(other, padx=6, pady=6, radius=12)
            card.pack(fill="x")
            for path, text in recent:
                picture = desenho.icon(card.body, "continuar", 16, theme.MUTED, theme.CARD)
                button = ttk.Button(card.body, text="  " + text, image=picture, compound="left", style="Foco.Item.TButton",
                                    command=lambda path=path: self.launch(lambda: os.startfile(path)))
                button.image = picture
                button.pack(anchor="w", fill="x")
                theme.tooltip(button, path.name)
        self.settle()
        self.window.deiconify()
        self.window.lift()

    def back(self, text: str = "", *, error: bool = False) -> None:
        self.busy = ""
        self.home()
        if text:
            self.say(text, error=error)

    def watch(self) -> None:
        self.launch(lambda: os.startfile(self.result.path))

    def launch(self, action) -> None:
        try:
            action()
        except OSError:
            messagebox.showinfo("Foco", "Não achei esse vídeo. Ele pode ter sido apagado ou mudado de lugar.", parent=self.window)

    def open_folder(self) -> None:
        if self.showing == "resultado" and self.result.path.is_file():
            subprocess.Popen(f'explorer.exe /select,"{self.result.path}"')
        else:
            self.launch(lambda: os.startfile(motor.place()))

    def cut_now(self, path: Path | None) -> None:
        if path is None or not path.is_file():
            self.toast("Não achei esse vídeo. Ele pode ter sido apagado ou mudado de lugar.")
            return
        from reels_abrir import start
        try:
            start("Reels Studio", APP_DIR / "reels_app.pyw", "--cortar", path, cwd=ROOT)
        except OSError:
            self.toast("Não consegui abrir o Reels Studio.")

    def open_studio(self) -> None:
        if not self.result.path.is_file():
            self.launch(lambda: os.stat(self.result.path))
            return
        from reels_abrir import start
        self.launch(lambda: start("Reels Studio", APP_DIR / "reels_app.pyw", "--cortar", self.result.path, cwd=ROOT))

    def erase(self) -> None:
        if not messagebox.askyesno("Foco", "Mandar este vídeo para a Lixeira?", parent=self.window, default="no"):
            return

        class Operation(ctypes.Structure):
            _fields_ = [("window", ctypes.c_void_p), ("action", ctypes.c_uint), ("source", ctypes.c_wchar_p), ("target", ctypes.c_wchar_p),
                        ("flags", ctypes.c_ushort), ("aborted", ctypes.c_int), ("names", ctypes.c_void_p), ("title", ctypes.c_wchar_p)]

        order = Operation(None, 3, str(self.result.path) + "\0", None, 0x0454, 0, None, None)  # apagar, com Lixeira, sem janelas
        ctypes.windll.shell32.SHFileOperationW(ctypes.byref(order))
        gone = not self.result.path.exists()
        self.back("O vídeo foi para a Lixeira." if gone else "Não consegui apagar. Feche o vídeo e tente de novo.", error=not gone)

    def take_photo(self) -> None:
        if self.busy:
            return
        try:
            source = self.source()
        except motor.FocoError as exc:
            self.say(str(exc), error=True)
            return
        self.busy = "foto"
        self.window.withdraw()
        cursor = self.values["cursor"]

        def work() -> None:
            time.sleep(0.4)  # espera a janela sumir da tela
            try:
                self.events.put(("foto", (motor.snapshot(ROOT, source, cursor=cursor), "")))
            except (motor.FocoError, OSError) as exc:
                self.events.put(("foto", (None, str(exc) if isinstance(exc, motor.FocoError) else "Não consegui salvar a foto. Tente de novo.")))

        Thread(target=work, daemon=True).start()

    def photo_key(self) -> None:
        """A tecla da foto não abre nem esconde a janela: fotografa o que está na frente."""
        if self.busy or self.counter is not None:
            return
        cursor = self.values["cursor"]
        try:
            source = self.recorder.source if self.recorder is not None else self.source() if self.showing == "inicio" else motor.monitors()[0]
        except motor.FocoError:
            source = motor.monitors()[0]

        def work() -> None:
            try:
                self.events.put(("foto_tecla", f"Foto salva em {motor.snapshot(ROOT, source, cursor=cursor).parent}"))
            except (motor.FocoError, OSError):
                self.events.put(("foto_tecla", "Não consegui salvar a foto. Tente de novo."))

        Thread(target=work, daemon=True).start()

    # ---------- rotina ----------
    def poll(self) -> None:
        try:
            while True:
                self.happened(*self.events.get_nowait())
        except queue.Empty:
            pass
        if self.recorder is not None:
            limit = self.values["limite"] * 60
            if limit and self.recorder.state == "gravando" and self.recorder.elapsed() >= limit:
                self.stop_recording()
            if not self.recorder.thread.is_alive():
                self.recorded()
            else:
                self.bar.refresh()
        self.watch_replay()
        if self.values["por_jogo"] and (self.recorder is not None or self.replay is not None):
            self.seen.look()
        self.watch_tray()
        self.listen(self.meter is not None and self.recorder is None and self.counter is None and self.window.state() == "normal")
        self.watch_camera(self.eye_view is not None and self.recorder is None and self.counter is None and self.window.state() == "normal")
        if self.meter is not None and self.ear is not None:
            self.meter.show(self.ear.level)
        if SIGNAL and motor.kernel32.WaitForSingleObject(ctypes.c_void_p(SIGNAL), 0) == 0 and self.recorder is None and not self.counter:
            self.show_window()  # abriram o Foco de novo: mostra esta janela
        live = self.recorder is not None or self.ear is not None or self.eye is not None or self.busy
        self.timer = self.window.after(80 if live else 250, self.poll)

    def happened(self, kind: str, value) -> None:
        if kind == "tecla":
            if value == 2:
                self.toggle_pause()
            elif value == 3:
                self.save_replay()
            elif value == 4:
                self.photo_key()
            elif value == 5:
                self.toggle_drawing()
            elif self.counter is not None:
                self.cancel_count()
            elif self.recorder is not None:
                self.stop_recording()
            else:
                if self.showing in ("resultado", "ajustes", "texto", "cortar", "outro"):
                    self.home()
                self.begin()
        elif kind == "replay":
            self.replay_starting = False
            if isinstance(value, str):
                self.replay_wait = time.monotonic() + 30
                if self.replay_error != value:
                    self.replay_error = value
                    self.say(value, error=True)
            else:
                self.replay = value
                if not self.values["replay"]:
                    self.end_replay()
        elif kind == "replay_salvo":
            self.replay_saving = False
            path = value[2]
            if path is not None:
                self.saved_path = path
            self.toast(value[0], ("Cortar agora", lambda: self.cut_now(path)) if path is not None and self.values["cortar_aviso"] else None)
            self.say(value[0], error=value[1])
        elif kind == "bandeja":
            if value == "salvar":
                self.save_replay()
            elif value == "cortar":
                self.cut_now(self.saved_path or next((path for path, _when in motor.recordings(1)), None))
            elif value == "fechar":
                self.window.after(1, self.quit)  # depois que esta rotina terminar
            elif self.recorder is None and not self.counter:
                self.show_window()
        elif kind == "ocupado":
            if self.showing == "ajustes" and self.last_part == "salvar":
                self.space_text.set(f"Os vídeos do Foco ocupam {size_text(value)}.")
        elif kind == "espaco":
            self.toast(value)
        elif kind == "som_pronto":
            self.sound_done(value)
        elif kind == "foto_tecla":
            self.toast(value)
        elif kind == "mics":
            self.mics = value
            if not value and self.values["mic"]:
                self.values["mic"] = False
                self.keep()
                if self.showing == "inicio":
                    self.home()
                self.say("Não achei o microfone. Ligue ele no computador e clique de novo.", error=True)
            elif self.showing == "inicio":
                self.mic_changed()
        elif kind == "cameras":
            self.cameras = value
            if not value and self.values["camera"]:
                self.values["camera"] = False
                self.keep()
                if self.showing == "inicio":
                    self.home()
                self.say("Não achei nenhuma câmera. Ligue ela no computador e clique de novo.", error=True)
            elif self.showing == "inicio":
                self.camera_changed()
        elif kind == "quadro":
            if value[0] is self.cutter:
                self.cutter.arrived(*value[1:])
        elif kind == "feito":
            value()
        elif kind == "pendentes":
            self.pending = [item for item in value if self.recorder is None or item[0] != self.recorder.folder]
            if self.showing == "inicio" and self.pending:
                self.show_pending()
                self.settle()
        elif kind == "andou":
            self.progress.configure(value=value[0])
            self.step.set(value[1])
        elif kind == "salvo":
            self.show_result(*value)
        elif kind == "falhou":
            self.pending = motor.unfinished(ROOT)
            self.back(value, error=True)
        elif kind == "foto":
            self.busy = ""
            self.window.deiconify()
            path, error = value
            self.say(error or f"Foto salva em {path.parent}.", error=bool(error))

    def close(self) -> None:
        if self.busy == "salvando":
            messagebox.showinfo("Foco", "Ainda estou salvando o vídeo. Espere terminar para fechar.", parent=self.window)
            return
        if self.values["replay"] and self.recorder is None and self.counter is None and self.values["ao_fechar"] != "sair":
            if self.values["ao_fechar"] == "bandeja" or self.showing == "fechar":
                self.to_tray()
            else:
                self.ask_close()
            return
        self.quit()

    def ask_close(self) -> None:
        p, page = self.p, self.new_page("Fechar o Foco?", back=self.home)
        self.showing = "fechar"
        card = self.box(page)
        self.small(card, "O Foco está guardando os últimos minutos. Se ele ficar perto do relógio, continua guardando escondido, e a tecla "
                         "de salvar funciona normalmente.")
        self.last_close = False
        always = tk.BooleanVar(master=self.window, value=False)
        always.trace_add("write", lambda *_: setattr(self, "last_close", always.get()))
        self.always = always
        ttk.Checkbutton(card, text="Fazer sempre assim, sem perguntar", variable=always).pack(anchor="w", pady=(p(4), 0))

        def go(name: str) -> None:
            if self.last_close:
                self.values["ao_fechar"] = name
                self.keep()
            self.to_tray() if name == "bandeja" else self.quit()

        ttk.Button(page, text="Deixar perto do relógio", style="Bg.Primary.TButton", command=lambda: go("bandeja")).pack(fill="x", pady=(0, p(8)))
        ttk.Button(page, text="Fechar completamente", style="Bg.TButton", command=lambda: go("sair")).pack(fill="x")
        self.settle()

    # ---------- perto do relógio ----------
    def watch_tray(self) -> None:
        """O ícone existe enquanto os últimos minutos estiverem ligados."""
        if not self.values["replay"]:
            self.tray_failed = False
            if self.tray is not None:
                self.tray.close()
                self.tray = None
        elif self.tray is None and not self.tray_failed and self.keys is not None:
            from foco_bandeja import Tray
            self.tray = Tray(APP_DIR / "foco_escuro.ico", "Foco: guardando os últimos minutos",
                             [("abrir", "Abrir o Foco"), ("salvar", "Salvar os últimos minutos"), ("cortar", "Cortar o último vídeo"), ("fechar", "Fechar completamente")],
                             lambda name: self.events.put(("bandeja", name)))
            if not self.tray.shown:
                self.tray.close()
                self.tray, self.tray_failed = None, True

    def to_tray(self) -> None:
        if self.showing == "fechar":
            self.home()
        self.watch_tray()
        if self.tray is None:
            self.window.iconify()  # sem o ícone não haveria como voltar
            return
        self.window.withdraw()
        key = self.values["tecla_replay"]
        self.toast("O Foco continua guardando, perto do relógio." + (f" Para salvar, aperte {key}." if key else ""))

    def hidden(self, event) -> None:
        """Diminuiu a janela com os últimos minutos ligados: sai da barra e fica só perto do relógio."""
        if event.widget is self.window and self.values["replay"] and self.tray is not None and self.recorder is None and self.counter is None:
            self.window.after_idle(lambda: self.window.state() == "iconic" and self.to_tray())

    def show_window(self) -> None:
        self.window.deiconify()
        self.window.lift()
        self.window.focus_force()

    def quit(self) -> None:
        if self.busy == "salvando":
            self.show_window()
            self.close()
            return
        self.window.after_cancel(self.timer)
        if self.tray is not None:
            self.tray.close()
            self.tray = None
        self.end_replay(wait=True)
        self.listen(False)
        if self.eye is not None:
            self.eye.stop()
        if self.keys is not None:
            self.keys.stop()
        self.window.destroy()


SIGNAL = 0


def only_one(hidden: bool = False) -> bool:
    """Segunda abertura só chama a janela que já existe."""
    global SIGNAL
    kernel32 = motor.kernel32
    kernel32.CreateEventW.restype = ctypes.c_void_p
    ctypes.set_last_error(0)
    SIGNAL = kernel32.CreateEventW(None, False, False, "ReelsStudio.Foco.Mostrar")
    if ctypes.get_last_error() == 183:  # já existe
        if not hidden:
            user32.AllowSetForegroundWindow(-1)
            kernel32.SetEvent(ctypes.c_void_p(SIGNAL))
        return False
    return True


def main() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # medidas em pixels reais em cada monitor
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ReelsStudio.Foco")
    except (AttributeError, OSError):
        pass
    hidden = HIDDEN in sys.argv[1:]
    if not only_one(hidden):
        return
    window = tk.Tk()
    app = Foco(window, hidden=hidden)
    if app.values["iniciar"]:
        start_with_windows(app.values["replay"])  # acerta o caminho se a pasta mudou de lugar
    if hidden:
        if app.values["replay"]:
            app.start_hidden()
        else:
            app.show_window()
    import reels_update
    app.updates = reels_update.Updates(window, ROOT, app.show_update, name="Foco")
    window.mainloop()
    if app.updates.reopen:
        motor.kernel32.CloseHandle(ctypes.c_void_p(SIGNAL))  # senão o novo acha que este ainda está aberto
        exe = ROOT / "Foco.exe"
        subprocess.Popen([str(exe)] if exe.is_file() else [sys.executable, str(Path(__file__).resolve())], cwd=str(ROOT))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        (ROOT / "foco_erro.log").write_text(traceback.format_exc(), encoding="utf-8")
        messagebox.showerror("Foco", "O Foco não abriu. Reinicie o computador e tente de novo.\nSe continuar, instale o Reels Studio outra vez.")
