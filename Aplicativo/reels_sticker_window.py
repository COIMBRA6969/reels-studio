"""Janela "Figurinhas": toca no vídeo pronto para colar setas, emojis e afins. Salva sempre uma cópia."""

from __future__ import annotations

from dataclasses import replace
from itertools import count
from pathlib import Path
from threading import Thread
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import traceback

from PIL import ImageTk

import reels_names
import reels_overlay
import reels_prefs
import reels_stickers
import reels_sheet
import reels_theme as theme
from reels_stickers import COLORS, EMOJIS, KINDS, MAX_STICKERS, Sticker

TITLE = "Figurinhas"


def free_output(video: Path) -> Path:
    """Nome novo ao lado do original, sem passar por cima de nada."""
    base = f"{reels_names.shown(video)[:45]} com figurinhas"
    for number in count(1):
        path = video.with_name(f"{base}{'' if number == 1 else f' {number}'}_EDITADO.mp4")
        if not path.exists():
            return path


class StickerWindow:
    def __init__(self, studio, video: Path):
        self.studio, self.source = studio, Path(video)
        self.stickers: list[Sticker] = []
        self.current: int | None = None
        self.moment = 0.0
        self.busy = self.loading = False
        self.base = self.shown = None
        self.after_id = None
        self.result = None
        width, height, self.seconds = reels_overlay.facts(studio.root, self.source)
        self.ratio = width / height
        px = studio.px
        window = self.window = reels_sheet.Sheet(studio.window)
        theme.window(window, TITLE)
        window.transient(studio.window)
        window.protocol("WM_DELETE_WINDOW", self.close)
        window.take = lambda photos, _videos, _sounds: bool(photos) and reels_stickers.picture_ok(str(photos[0])) and (
            self.add("imagem", str(photos[0])) or True)
        window.bind("<Escape>", lambda _event: self.close())
        window.bind("<Delete>", lambda _event: self.remove())

        base = tk.Frame(window, bg=theme.BG)
        base.pack(side="bottom", fill="x", padx=px(14), pady=px(10))
        self.save_btn = studio.button(base, "Salvar vídeo com figurinhas", self.save, style="Bg.Primary.TButton")
        self.save_btn.pack(side="right")
        self.note = tk.StringVar(master=window, value="Escolha uma figurinha e arraste no vídeo.")
        studio.flow(base, variable=self.note, bg=theme.BG).pack(side="left", fill="x", expand=True, padx=(0, px(10)))

        side = theme.ScrollPage(window)
        side.configure(width=px(320))
        side.pack(side="right", fill="y", padx=(0, px(8)), pady=(px(10), 0))
        side.pack_propagate(False)
        panel = side.inner
        left = tk.Frame(window, bg=theme.BG)
        left.pack(side="left", fill="both", expand=True, padx=px(14), pady=(px(10), 0))

        self.time_text = tk.StringVar(master=window)
        slider_row = tk.Frame(left, bg=theme.BG)
        slider_row.pack(side="bottom", fill="x", pady=(px(6), 0))
        studio.label(slider_row, variable=self.time_text, color=theme.MUTED, bg=theme.BG).pack(side="right")
        self.seek_var = tk.DoubleVar(master=window)
        ttk.Scale(slider_row, from_=0, to=max(.1, self.seconds - .1), variable=self.seek_var,
                  command=lambda _value: self.seek(), style="Horizontal.TScale").pack(
            side="left", fill="x", expand=True, padx=(0, px(8)))
        self.canvas = tk.Canvas(left, bg="black", highlightthickness=0, width=px(200), height=px(300))
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda _event: self.load(250))
        self.canvas.bind("<Button-1>", self.press)
        self.canvas.bind("<B1-Motion>", self.drag)

        def title(text):
            studio.label(panel, text, bg=theme.BG, bold=True).pack(anchor="w", pady=(px(8), px(4)))

        title("Colocar")
        grid = tk.Frame(panel, bg=theme.BG)
        grid.pack(fill="x")
        choices = [*KINDS.items(), ("Emoji ▾", "emoji"), ("Imagem", "imagem")]
        for index, (name, kind) in enumerate(choices):
            grid.grid_columnconfigure(index % 3, weight=1, uniform="kind")
            button = studio.button(grid, name, lambda chosen=kind: self.choose(chosen), style="Compact.TButton")
            button.grid(row=index // 3, column=index % 3, sticky="ew", padx=(0, px(4)), pady=(0, px(4)))
            if kind == "emoji":
                self.emoji_button = button

        studio.button(panel, "Procurar figurinhas…", self.search_emoji, style="Bg.TButton").pack(fill="x", pady=(px(2), 0))

        self.tools = tk.Frame(panel, bg=theme.BG)

        def scale(text, low, high, variable, field):
            row = tk.Frame(self.tools, bg=theme.BG)
            row.pack(fill="x", pady=(px(4), 0))
            studio.label(row, text, color=theme.MUTED, bg=theme.BG).pack(side="left")
            ttk.Scale(row, from_=low, to=high, variable=variable, style="Horizontal.TScale",
                      command=lambda _value: self.change(**{field: int(variable.get())})).pack(
                side="right", fill="x", expand=True, padx=(px(10), px(4)))

        studio.label(self.tools, "A escolhida", bg=theme.BG, bold=True).pack(anchor="w", pady=(px(6), 0))
        self.size_var = tk.DoubleVar(master=window, value=25)
        self.turn_var = tk.DoubleVar(master=window, value=0)
        scale("Tamanho", 6, 90, self.size_var, "size")
        scale("Girar", -180, 180, self.turn_var, "turn")
        colors = tk.Frame(self.tools, bg=theme.BG)
        colors.pack(fill="x", pady=(px(8), 0))
        for color in COLORS:
            dot = tk.Frame(colors, bg=color, width=px(26), height=px(26), cursor="hand2", highlightthickness=1,
                           highlightbackground=theme.BORDER)
            dot.pack(side="left", padx=(0, px(6)))
            dot.bind("<Button-1>", lambda _event, chosen=color: self.change(color=chosen))
        self.whole = tk.BooleanVar(master=window, value=True)
        ttk.Checkbutton(self.tools, text="Aparece o vídeo todo", variable=self.whole, command=self.all_time,
                        style="Bg.TCheckbutton").pack(anchor="w", pady=(px(8), 0))
        times = tk.Frame(self.tools, bg=theme.BG)
        times.pack(fill="x", pady=(px(4), 0))
        times.grid_columnconfigure(0, weight=1, uniform="time")
        times.grid_columnconfigure(1, weight=1, uniform="time")
        studio.button(times, "Começa aqui", lambda: self.mark("start"), style="Compact.TButton").grid(
            row=0, column=0, sticky="ew", padx=(0, px(4)))
        studio.button(times, "Termina aqui", lambda: self.mark("end"), style="Compact.TButton").grid(
            row=0, column=1, sticky="ew")
        self.span_text = tk.StringVar(master=window)
        studio.label(self.tools, variable=self.span_text, color=theme.MUTED, bg=theme.BG).pack(anchor="w", pady=(px(4), 0))
        studio.button(self.tools, "Tirar esta figurinha", self.remove, style="Bg.TButton").pack(anchor="w", pady=(px(6), 0))

        theme.fit(window, 960, 640, parent=studio.window)
        self.sync()

    def alive(self) -> bool:
        return bool(self.window.winfo_exists())

    # -- quadro ------------------------------------------------------------
    def area(self) -> tuple[int, int, int, int]:
        """Onde o quadro fica no desenho: esquerda, topo, largura, altura."""
        width, height = max(40, self.canvas.winfo_width()), max(40, self.canvas.winfo_height())
        tall = min(height, round(width / self.ratio))
        wide = round(tall * self.ratio)
        return (width - wide) // 2, (height - tall) // 2, wide, tall

    def seek(self) -> None:
        self.moment = round(float(self.seek_var.get()), 1)
        self.load(150)
        self.sync()

    def load(self, delay: int) -> None:
        if self.after_id is not None:
            self.window.after_cancel(self.after_id)
        self.after_id = self.window.after(delay, self.read)

    def read(self) -> None:
        self.after_id = None
        try:
            self.base = reels_overlay.frame(self.studio.root, self.source, self.moment, max(2, self.area()[3] // 2 * 2))
        except Exception:
            self.studio.history.append(traceback.format_exc())
            self.note.set("Não consegui mostrar este momento do vídeo.")
            return
        self.paint()

    def paint(self) -> None:
        if self.base is None:
            return
        left, top, wide, tall = self.area()
        picture = self.base.resize((wide, tall)) if self.base.size != (wide, tall) else self.base
        self.shown = ImageTk.PhotoImage(reels_stickers.put(picture, self.stickers, self.moment), master=self.window)
        self.canvas.delete("all")
        self.canvas.create_image(left, top, image=self.shown, anchor="nw")
        if self.current is not None and reels_stickers.visible(self.stickers[self.current], self.moment):
            box = reels_stickers.box_of(self.stickers[self.current], (wide, tall))
            self.canvas.create_rectangle(left + box[0], top + box[1], left + box[2], top + box[3],
                                         outline="#ffffff", dash=(4, 3))

    def point(self, event) -> tuple[float, float]:
        left, top, wide, tall = self.area()
        return min(max(event.x - left, 0), wide), min(max(event.y - top, 0), tall)

    def press(self, event) -> None:
        x, y = self.point(event)
        _left, _top, wide, tall = self.area()
        found = reels_stickers.touched(self.stickers, (x, y), (wide, tall), self.moment)
        if found is not None:
            self.current = found
            self.grab = self.stickers[found].x - x / wide, self.stickers[found].y - y / tall
        else:
            self.grab = None
        self.load_controls()
        self.paint()

    def drag(self, event) -> None:
        if self.current is None or self.grab is None or self.busy:
            return
        x, y = self.point(event)
        _left, _top, wide, tall = self.area()
        self.change(x=min(max(x / wide + self.grab[0], 0), 1), y=min(max(y / tall + self.grab[1], 0), 1))

    # -- figurinhas ----------------------------------------------------------
    def choose(self, kind: str) -> None:
        if self.busy:
            return
        if kind == "emoji":
            menu = tk.Menu(self.window, tearoff=False, background=theme.CARD, foreground=theme.TEXT,
                           activebackground=theme.ACCENT, activeforeground=theme.ON_ACCENT, font=("Segoe UI Emoji", 14))
            for index, emoji in enumerate(e for e in EMOJIS if e != "️"):
                menu.add_command(label=emoji, columnbreak=index % 8 == 0 and index > 0,
                                 command=lambda chosen=emoji: self.add("emoji", chosen))
            self.emoji_menu = menu
            menu.tk_popup(self.emoji_button.winfo_rootx(), self.emoji_button.winfo_rooty())
        elif kind == "imagem":
            name = filedialog.askopenfilename(parent=self.window, title="Escolha uma imagem",
                                              filetypes=[("Imagens", "*.png *.jpg *.jpeg *.webp")])
            if name:
                if not reels_stickers.picture_ok(name):
                    self.note.set("Não consegui abrir essa imagem.")
                    return
                self.add("imagem", name)
        else:
            self.add(kind, "")

    def search_emoji(self) -> None:
        if self.busy:
            return
        from reels_emoji_window import EmojiWindow

        self.picker = EmojiWindow(self.window, self.studio.root,
                                  lambda emoji: self.alive() and self.add("emoji", emoji))

    def add(self, kind: str, content: str) -> None:
        if len(self.stickers) >= MAX_STICKERS:
            self.note.set(f"Cabem até {MAX_STICKERS} figurinhas.")
            return
        previous = self.stickers[self.current].color if self.current is not None else COLORS[0]
        self.stickers.append(Sticker(kind=kind, content=content, color=previous,
                                     y=.3 + .08 * (len(self.stickers) % 6), start=0.0, end=self.seconds))
        self.current = len(self.stickers) - 1
        self.note.set("Arraste para o lugar. O quadriculado esconde o que estiver embaixo." if kind == "esconder"
                      else "Arraste para o lugar certo.")
        self.load_controls()
        self.paint()

    def load_controls(self) -> None:
        if self.current is not None:
            item = self.stickers[self.current]
            self.size_var.set(item.size)
            self.turn_var.set(item.turn)
            self.whole.set(item.start <= 0 and item.end >= self.seconds)
        self.sync()

    def change(self, **values) -> None:
        if self.current is None or self.busy:
            return
        self.stickers[self.current] = replace(self.stickers[self.current], **values)
        self.paint()
        self.sync()

    def all_time(self) -> None:
        if self.whole.get():
            self.change(start=0.0, end=self.seconds)
        else:
            start = min(self.moment, max(0.0, self.seconds - 1))
            self.change(start=start, end=min(self.seconds, start + 3))

    def mark(self, edge: str) -> None:
        if self.current is None:
            return
        item = self.stickers[self.current]
        if edge == "start":
            start = min(self.moment, self.seconds - .2)
            self.change(start=start, end=item.end if item.end > start else min(self.seconds, start + 3))
        else:
            end = max(self.moment, .2)
            self.change(end=end, start=item.start if item.start < end else max(0.0, end - 3))
        self.whole.set(False)

    def remove(self) -> None:
        if self.current is None or self.busy:
            return
        del self.stickers[self.current]
        self.current = None
        self.paint()
        self.sync()

    def sync(self) -> None:
        self.time_text.set(f"{self.moment:.1f} s de {self.seconds:.1f} s".replace(".", ","))
        if self.current is None:
            self.tools.pack_forget()
        else:
            self.tools.pack(fill="x")
            item = self.stickers[self.current]
            self.span_text.set(f"De {item.start:.1f} s até {min(item.end, self.seconds):.1f} s".replace(".", ","))
        self.save_btn.configure(state="normal" if self.stickers and not self.busy else "disabled")

    # -- salvar -----------------------------------------------------------
    def work(self, message: str, job, done) -> None:
        """Roda fora da tela; a janela só confere de tempos em tempos se acabou."""
        self.busy, box = True, []
        self.note.set(message)
        self.sync()

        def run() -> None:
            try:
                box.append((True, job()))
            except Exception:
                box.append((False, traceback.format_exc()))

        def check() -> None:
            if not box:
                self.window.after(150, check)
                return
            self.busy = False
            ok, value = box[0]
            if ok:
                done(value)
            else:
                self.studio.history.append(value)
                self.note.set("Não consegui salvar. Confira o espaço no disco e tente de novo.")
            if self.alive():
                self.sync()

        Thread(target=run, daemon=False).start()
        self.window.after(150, check)

    def save(self) -> None:
        if self.busy or not self.stickers:
            return
        items, root = list(self.stickers), self.studio.root

        def checked(covered) -> None:
            if covered is not None and not messagebox.askyesno(
                    TITLE, f"Uma figurinha parece estar em cima da legenda (perto de {covered:.0f} s).\n"
                    "Salvar assim mesmo?", parent=self.window):
                self.seek_var.set(covered)
                self.seek()
                self.note.set("Arraste a figurinha para não cobrir a legenda.")
                return
            output = free_output(self.source)
            self.window.after(0, lambda: self.work(
                "Criando o vídeo… pode levar um pouco.",
                lambda: reels_overlay.apply(root, self.source, items, output), self.saved))

        self.work("Conferindo se alguma figurinha cobre a legenda…",
                  lambda: reels_overlay.covered_caption(root, self.source, items), checked)

    def saved(self, path: Path) -> None:
        self.result = path
        copy_warning = reels_prefs.copy_ready(self.studio.root, path)
        self.studio.stickers_saved(path)
        messagebox.showinfo(TITLE, f"Pronto! O vídeo “{reels_names.shown(path)}” está em Meus Reels.\n"
                            "O original continua lá, sem figurinhas."
                            + (f"\n\n{copy_warning}" if copy_warning else ""), parent=self.window)
        self.window.destroy()

    def close(self) -> None:
        if self.busy:
            self.note.set("Espere o vídeo ficar pronto.")
            return
        if self.stickers and self.result is None and not messagebox.askyesno(
                TITLE, "Fechar sem salvar as figurinhas?", parent=self.window):
            return
        self.window.destroy()
