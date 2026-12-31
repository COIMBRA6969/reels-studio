"""Texto para ler enquanto grava: rola sozinho numa janela no alto da tela, que só a pessoa vê."""

from __future__ import annotations

import time
import tkinter as tk
from tkinter import font as tkfont

import foco_desenho as desenho
import foco_gravar as motor
import reels_theme as theme

LETTERS = {"pequena": 15, "media": 20, "grande": 27}
SLOWEST, FASTEST, STEP = 60, 260, 15  # palavras por minuto


class Reader(tk.Toplevel):
    """``recorder`` None é só para ver como fica. Rola quando está gravando e espera quando pausa."""

    def __init__(self, app, recorder, private, round_window, on_close):
        super().__init__(app.window, background=theme.EDGE)
        self.withdraw()
        self.app, self.recorder, self.on_close = app, recorder, on_close
        p = self.p = lambda value: theme.px(self, value)
        self.overrideredirect(True)
        self.attributes("-topmost", True, "-alpha", 0.95)
        body = tk.Frame(self, background=theme.CARD)
        body.pack(fill="both", expand=True, padx=1, pady=1)
        head = tk.Frame(body, background=theme.CARD)
        head.pack(fill="x", padx=p(10), pady=(p(6), 0))
        name = tk.Label(head, text="Só você vê este texto", font=(theme.FONT, 9), background=theme.CARD, foreground=theme.MUTED)
        name.pack(side="left", padx=(p(4), 0))

        def button(name, action, tip, side="right"):
            made = desenho.RoundButton(head, name, 30, action, background=theme.CARD, kind="liso", tip=tip)
            made.pack(side=side, padx=p(1))
            return made

        button("fechar", self.close, "Fechar o texto")
        button("mais", lambda: self.faster(STEP), "Rolar mais rápido")
        button("menos", lambda: self.faster(-STEP), "Rolar mais devagar")
        self.play = button("pausar", self.toggle, lambda: "Continuar rolando" if self.held else "Parar de rolar")
        button("desfazer", self.back, "Voltar um pouco")
        for widget in (head, name):
            widget.configure(cursor="fleur")
            widget.bind("<ButtonPress-1>", self.hold)
            widget.bind("<B1-Motion>", self.drag)

        screens = [screen.rect for screen in motor.monitors()]
        source = recorder.source.rect if recorder is not None else screens[0]
        middle = source[0] + source[2] // 2, source[1] + source[3] // 2
        screen = next((box for box in screens if box[0] <= middle[0] < box[0] + box[2] and box[1] <= middle[1] < box[1] + box[3]), screens[0])
        self.wide, self.high = min(p(640), screen[2] * 3 // 4), min(p(210), screen[3] * 2 // 5)
        self.geometry(f"{self.wide}x{self.high}{screen[0] + (screen[2] - self.wide) // 2:+d}{screen[1] + p(10):+d}")

        lines = tk.Frame(body, background=theme.CARD)
        lines.pack(fill="both", expand=True, padx=(p(6), p(14)), pady=(p(2), p(8)))
        self.font = tkfont.Font(self, family=theme.FONT, size=LETTERS[app.values["texto_letra"]], weight="bold")
        self.step = round(self.font.metrics("linespace") * 1.15)
        mark = tk.Canvas(lines, width=p(14), background=theme.CARD, highlightthickness=0)  # a setinha mostra a linha da vez
        mark.pack(side="left", fill="y")
        middle, size = self.step + self.step // 2, p(5)
        mark.create_polygon(p(2), middle - size, p(2) + size * 1.3, middle, p(2), middle + size, fill=theme.ACCENT_MARK)
        self.page = tk.Canvas(lines, background=theme.CARD, highlightthickness=0, yscrollincrement=1)
        self.page.pack(side="left", fill="both", expand=True, padx=(p(4), 0))
        self.words = max(1, len(app.values["texto"].split()))
        rows = self.wrap(app.values["texto"], self.wide - p(44))
        for number, row in enumerate(rows):
            if row:
                self.page.create_text(0, (number + 1) * self.step, text=row, anchor="nw", font=self.font, fill=theme.TEXT)
        self.long = max(1, len(rows)) * self.step
        self.page.configure(scrollregion=(0, 0, self.wide, self.long + 4 * self.high))
        self.place, self.shown, self.held, self.before, self.wait = 0.0, 0, False, 0.0, 1.5
        self.page.bind("<MouseWheel>", lambda event: self.jump(-event.delta / 120 * self.step))
        self.hidden = private(self)
        round_window(self, p(22))
        self.timer = None

    def wrap(self, text: str, width: int) -> list[str]:
        """Cada linha é um pedaço à parte: a tela só redesenha as que aparecem, mesmo num texto enorme."""
        sizes: dict[str, int] = {}

        def size(word: str) -> int:
            if word not in sizes:
                sizes[word] = self.font.measure(word)
            return sizes[word]

        space, rows = size(" "), []
        for paragraph in text.strip().splitlines():
            row, used = [], 0
            for word in paragraph.split():
                if row and used + space + size(word) > width:
                    rows.append(" ".join(row))
                    row, used = [], 0
                used += size(word) + (space if row else 0)
                row.append(word)
            rows.append(" ".join(row))
        return rows

    def begin(self) -> None:
        self.deiconify()
        self.lift()
        self.before = time.perf_counter()
        self.roll()

    @property
    def rolling(self) -> bool:
        return not self.held and (self.recorder is None or self.recorder.state == "gravando") and self.place < self.long - self.step

    def roll(self) -> None:
        now = time.perf_counter()
        passed, self.before = min(0.2, now - self.before), now
        moving = self.rolling
        if moving and self.wait > 0:  # um instante para a pessoa achar a primeira linha
            self.wait -= passed
        elif moving:
            self.place += passed * self.long * self.app.values["texto_ritmo"] / (60 * self.words)
            self.show()
        self.timer = self.after(33 if moving else 150, self.roll)

    def show(self) -> None:
        self.place = min(max(self.place, 0.0), max(0, self.long - self.step))
        if int(self.place) != self.shown:
            self.page.yview_scroll(int(self.place) - self.shown, "units")
            self.shown = int(self.place)

    def jump(self, amount: float) -> None:
        self.place += amount
        self.show()

    def back(self) -> None:
        self.jump(-3 * self.step)
        self.wait = 0.6

    def toggle(self) -> None:
        self.held = not self.held
        self.play.set(name="continuar" if self.held else "pausar")

    def faster(self, amount: int) -> None:
        self.app.values["texto_ritmo"] = min(max(self.app.values["texto_ritmo"] + amount, SLOWEST), FASTEST)
        self.app.keep()

    def hold(self, event) -> None:
        self.grip = event.x_root - self.winfo_x(), event.y_root - self.winfo_y()

    def drag(self, event) -> None:
        self.geometry(f"{event.x_root - self.grip[0]:+d}{event.y_root - self.grip[1]:+d}")
        self.update_idletasks()

    def close(self) -> None:
        if self.timer is not None:
            self.after_cancel(self.timer)
        self.destroy()
        self.on_close()
