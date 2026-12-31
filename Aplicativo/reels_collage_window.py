"""Janela da montagem de fotos: o desenho aparece pronto enquanto a pessoa mexe, como no Layout do Instagram."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Thread
import tkinter as tk
from tkinter import filedialog, ttk

from PIL import Image, ImageOps, ImageTk

import reels_collage as engine
from reels_collage import LAYOUTS, MOST, SHAPES, Slot
import reels_sheet
import reels_theme as theme

PHOTO_EDGE = 2600  # tamanho guardado de cada foto: sobra para a montagem e não enche a memória
SHAPE_NAMES = {"4:5": "Feed em pé", "1:1": "Quadrado", "9:16": "Story e Reels", "16:9": "Deitado"}


class CollageWindow:
    """``done(imagem, [arquivos])`` recebe a montagem pronta."""

    def __init__(self, parent, read, types, done, names=()):
        self.read, self.types, self.done = read, types, done
        px = self.px = lambda value: theme.px(parent, value)
        self.photos: list[Image.Image] = []
        self.small: list[Image.Image] = []
        self.files: list[Path] = []
        self.slots: list[Slot] = []
        self.boxes: list = []
        self.layout, self.chosen, self.drag, self.pending, self.busy = 0, -1, None, None, False
        self.closed = False
        self.events: SimpleQueue = SimpleQueue()
        top = self.top = reels_sheet.Sheet(parent)
        top.withdraw()
        theme.window(top, "Montagem de fotos")
        top.configure(bg=theme.BG)

        foot = tk.Frame(top, bg=theme.BG)
        foot.pack(side="bottom", fill="x", padx=px(16), pady=(px(8), px(14)))
        self.ready = ttk.Button(foot, text="Usar esta montagem", command=self.finish, style="Bg.Primary.TButton")
        self.ready.pack(side="right")
        ttk.Button(foot, text="Cancelar", command=self.close, style="Bg.Ghost.TButton").pack(side="right", padx=(0, px(8)))
        self.told = tk.StringVar(master=top)
        tk.Label(foot, textvariable=self.told, bg=theme.BG, fg=theme.MUTED, font=theme.BODY, anchor="w", justify="left",
                 wraplength=px(480)).pack(side="left", fill="x", expand=True)

        side = tk.Frame(top, bg=theme.BG, width=px(300))
        side.pack(side="right", fill="y", padx=(px(6), px(16)), pady=(px(14), 0))
        side.pack_propagate(False)
        self.add = ttk.Button(side, text="Escolher fotos", command=self.choose, style="Bg.Primary.TButton")
        self.add.pack(fill="x")
        self.heading(side, "Formato")
        self.shape = tk.StringVar(master=top, value="4:5")
        self.segment(side, SHAPE_NAMES, self.shape, self.refit, 2)
        self.heading(side, "Desenho")
        self.designs = tk.Canvas(side, bg=theme.BG, highlightthickness=0, height=px(116), cursor="hand2")
        self.designs.pack(fill="x")
        self.designs.bind("<Button-1>", self.pick_design)
        self.gap = self.slider(side, "Linha entre as fotos", 0, 8, 1.5)
        self.corner = self.slider(side, "Cantos redondos", 0, 100, 0)
        self.heading(side, "Cor da linha")
        self.color = tk.StringVar(master=top, value="#ffffff")
        self.segment(side, {"#ffffff": "Branco", "#000000": "Preto", "#f3e9dc": "Bege", "outra": "Outra…"}, self.color, self.pick_color, 4)
        self.line = "#ffffff"
        self.tools = tk.Frame(side, bg=theme.BG)
        self.heading(self.tools, "Foto escolhida")
        grid = tk.Frame(self.tools, bg=theme.BG)
        grid.pack(fill="x")
        for index, (name, action) in enumerate((("Trocar", self.swap_file), ("Tirar", self.drop), ("Girar", self.turn), ("Espelhar", self.mirror),
                                                ("Aproximar", lambda: self.closer(1.2)), ("Afastar", lambda: self.closer(1 / 1.2)))):
            grid.grid_columnconfigure(index % 3, weight=1, uniform="foto")
            ttk.Button(grid, text=name, command=action, style="Bg.Niche.TButton").grid(row=index // 3, column=index % 3, sticky="ew", padx=1, pady=1)

        self.view = tk.Canvas(top, bg="black", highlightthickness=0, width=px(540), height=px(560))
        self.view.pack(side="left", fill="both", expand=True, padx=(px(16), px(6)), pady=(px(14), 0))
        for event, action in (("<Configure>", lambda _e: self.request()), ("<Button-1>", self.press), ("<B1-Motion>", self.move),
                              ("<ButtonRelease-1>", self.release), ("<Motion>", self.hover), ("<MouseWheel>", self.wheel)):
            self.view.bind(event, action)
        top.bind("<Delete>", lambda _event: self.drop())
        top.bind("<Escape>", lambda _event: self.close())
        top.protocol("WM_DELETE_WINDOW", self.close)
        self.shown = (0, 0, 1, 1)
        self.sync()
        theme.fit(top, parent=parent)
        top.deiconify()
        self.poll()
        top.take = lambda photos, _videos, _sounds: bool(photos) and not self.busy and (self.load(photos) or True)
        if names:
            self.load(names)

    # -- peças da tela
    def heading(self, parent, text: str) -> None:
        tk.Label(parent, text=text, bg=theme.BG, fg=theme.TEXT, font=theme.BOLD, anchor="w").pack(fill="x", pady=(self.px(10), self.px(4)))

    def segment(self, parent, options: dict, variable, action, wide: int) -> None:
        box = tk.Frame(parent, bg=theme.BG)
        box.pack(fill="x")
        for index, (value, name) in enumerate(options.items()):
            box.grid_columnconfigure(index % wide, weight=1, uniform="partes")
            ttk.Radiobutton(box, text=name, value=value, variable=variable, command=action, style="Bg.Segment.TRadiobutton").grid(
                row=index // wide, column=index % wide, sticky="ew", padx=1, pady=1)

    def slider(self, parent, name: str, low: float, high: float, value: float):
        self.heading(parent, name)
        made = ttk.Scale(parent, from_=low, to=high, value=value, orient="horizontal", style="Horizontal.TScale", command=lambda _value: self.request())
        made.pack(fill="x")
        theme.seek_bar(made)
        return made

    def sync(self) -> None:
        amount = len(self.photos)
        self.ready.state(["!disabled" if amount >= 2 and not self.busy else "disabled"])
        self.add.state(["disabled" if self.busy or amount >= MOST else "!disabled"])
        self.add.configure(text="Escolher fotos" if not amount else f"Pôr mais fotos ({amount} de {MOST})",
                           style="Bg.Primary.TButton" if amount < 2 else "Bg.TButton")
        if 0 <= self.chosen < len(self.slots):
            self.tools.pack(fill="x")
        else:
            self.tools.pack_forget()
        self.told.set("Abrindo as fotos…" if self.busy else "Escolha de 2 a 9 fotos. Dá para escolher todas de uma vez." if not amount else
                      "Ponha mais uma foto para começar." if amount == 1 else
                      "Arraste para acertar a foto, ou solte em cima de outra para trocar as duas. A roda do mouse aproxima. Puxe as linhas para mudar os tamanhos.")
        self.draw_designs()
        self.request()

    # -- fotos
    def choose(self) -> None:
        if self.busy:
            return
        names = filedialog.askopenfilenames(parent=self.top, title="Escolha as fotos", filetypes=self.types)
        if names:
            self.load(names)

    def swap_file(self) -> None:
        if self.busy or not 0 <= self.chosen < len(self.slots):
            return
        name = filedialog.askopenfilename(parent=self.top, title="Escolha a foto", filetypes=self.types)
        if name:
            self.load([name], self.slots[self.chosen].photo)

    def load(self, names, instead: int | None = None) -> None:
        room = 1 if instead is not None else MOST - len(self.photos)
        names, extra = [Path(name) for name in names][:room], max(0, len(names) - room)
        self.busy = True
        self.sync()

        def run() -> None:
            found, wrong = [], []
            for path in names:
                try:
                    photo = self.read(path, max_edge=PHOTO_EDGE)
                    small = photo.copy()
                    small.thumbnail((900, 900), Image.Resampling.LANCZOS)
                    found.append((path, photo, small))
                except (OSError, ValueError):
                    wrong.append(path.name)
            self.events.put((found, wrong, extra, instead))

        Thread(target=run, daemon=True).start()

    def poll(self) -> None:
        if self.closed:
            return
        try:
            found, wrong, extra, instead = self.events.get_nowait()
        except Empty:
            pass
        else:
            self.busy = False
            for path, photo, small in found:
                if instead is not None:
                    self.files[instead], self.photos[instead], self.small[instead] = path, photo, small
                    self.slots = [Slot(instead) if slot.photo == instead else slot for slot in self.slots]
                else:
                    self.slots.append(Slot(len(self.photos)))
                    self.files.append(path)
                    self.photos.append(photo)
                    self.small.append(small)
            if instead is None and found:
                self.layout = 0
                self.boxes = list(LAYOUTS[len(self.slots)][0])
            self.sync()
            if wrong or extra:
                self.told.set((f"Não consegui abrir: {', '.join(wrong[:3])}. " if wrong else "") + (f"Cabem {MOST} fotos; {extra} ficaram de fora." if extra else ""))
        self.top.after(60, self.poll)

    def drop(self) -> None:
        if self.busy or not 0 <= self.chosen < len(self.slots):
            return
        gone = self.slots.pop(self.chosen).photo
        for items in (self.files, self.photos, self.small):
            items.pop(gone)
        self.slots = [replace(slot, photo=slot.photo - (slot.photo > gone)) for slot in self.slots]
        self.chosen, self.layout = -1, 0
        self.boxes = list(LAYOUTS[len(self.slots)][0]) if self.slots else []
        self.sync()

    def change(self, **values) -> None:
        if 0 <= self.chosen < len(self.slots):
            slot = replace(self.slots[self.chosen], **values)
            self.slots[self.chosen] = engine.settle(slot, self.small[slot.photo].size, self.room(self.chosen))
            self.request()

    def turn(self) -> None:
        if 0 <= self.chosen < len(self.slots):
            self.change(turns=(self.slots[self.chosen].turns + 1) % 4, x=.5, y=.5)

    def mirror(self) -> None:
        if 0 <= self.chosen < len(self.slots):
            slot = self.slots[self.chosen]
            self.change(flip=not slot.flip, x=1 - slot.x)

    def closer(self, times: float) -> None:
        if 0 <= self.chosen < len(self.slots):
            self.change(zoom=self.slots[self.chosen].zoom * times)

    # -- desenhos e cores
    def refit(self) -> None:
        self.draw_designs()
        self.request()

    def draw_designs(self) -> None:
        """Miniaturas de cada desenho para esta quantidade de fotos; a escolhida fica marcada."""
        view, px = self.designs, self.px
        view.delete("all")
        self.design_spots = []
        choices = LAYOUTS.get(len(self.slots), []) if len(self.slots) > 1 else []
        ratio, high = SHAPES[self.shape.get()], px(46)
        wide = round(high * min(ratio, 1.4))
        step = wide + px(10)
        across = max(1, px(280) // step)
        for index, boxes in enumerate(choices):
            left, top = index % across * step + 3, index // across * (high + px(10)) + 3
            self.design_spots.append((left, top, left + wide, top + high))
            for box in boxes:
                view.create_rectangle(left + box[0] * wide + 1, top + box[1] * high + 1, left + box[2] * wide - 1, top + box[3] * high - 1,
                                      fill=theme.ACCENT_MARK if index == self.layout else theme.MUTED, outline="")
        view.configure(height=max(px(20), -(-len(choices) // across) * (high + px(10)) + 4))
        if not choices:
            view.create_text(2, px(10), text="Aparecem quando você puser as fotos.", anchor="w", fill=theme.MUTED, font=theme.BODY)

    def pick_design(self, event) -> None:
        for index, (left, top, right, down) in enumerate(self.design_spots):
            if left <= event.x <= right and top <= event.y <= down:
                self.layout, self.boxes = index, list(LAYOUTS[len(self.slots)][index])
                self.draw_designs()
                self.request()

    def pick_color(self) -> None:
        if self.color.get() == "outra":
            from tkinter import colorchooser
            chosen = colorchooser.askcolor(self.line, parent=self.top, title="Cor da linha")[1]
            if chosen:
                self.line = chosen
        else:
            self.line = self.color.get()
        self.request()

    # -- prévia
    def looks(self) -> dict:
        return dict(gap=float(self.gap.get()), corner=round(float(self.corner.get())), color=self.line)

    def room(self, index: int) -> tuple[int, int]:
        left, top, right, down = engine.placed(self.boxes[index], self.shown[2:], float(self.gap.get()))
        return right - left, down - top

    def request(self) -> None:
        if self.pending is None and not self.closed:
            self.pending = self.top.after(12, self.paint)

    def paint(self) -> None:
        self.pending = None
        view, px = self.view, self.px
        width, height = view.winfo_width(), view.winfo_height()
        view.delete("all")
        if width < 40:
            return
        ratio, margin = SHAPES[self.shape.get()], px(12)
        wide = min(width - 2 * margin, (height - 2 * margin) * ratio)
        size = max(10, round(wide)), max(10, round(wide / ratio))
        left, top = (width - size[0]) // 2, (height - size[1]) // 2
        self.shown = (left, top, *size)
        if not self.slots:
            view.create_rectangle(left, top, left + size[0], top + size[1], outline=theme.MUTED, dash=(5, 5))
            view.create_text(width / 2, height / 2, text="Clique aqui para escolher as fotos", fill="#c9c9d1", font=theme.BOLD)
            return
        image = engine.render(self.small, self.slots, self.boxes, size, fast=True, **self.looks())
        self.picture = ImageTk.PhotoImage(image, master=self.top)
        view.create_image(left, top, anchor="nw", image=self.picture)
        if 0 <= self.chosen < len(self.slots):
            self.outline(self.chosen, theme.ACCENT_MARK)
        if self.drag and self.drag[0] == "foto":
            _what, index, _start, _slot, spot = self.drag
            over = self.cell_at(*spot)
            if over not in (index, -1):  # solta aqui e as duas trocam de lugar
                self.outline(over, "#51cf66")
                small = ImageOps.fit(engine.turned(self.small[self.slots[index].photo], self.slots[index]), (px(84), px(84)))
                self.ghost = ImageTk.PhotoImage(small, master=self.top)
                view.create_image(*spot, image=self.ghost)
                view.create_text(spot[0], spot[1] + px(54), text="Solte para trocar", fill="white", font=theme.BOLD)

    def outline(self, index: int, color: str) -> None:
        left, top, right, down = engine.placed(self.boxes[index], self.shown[2:], float(self.gap.get()))
        x, y = self.shown[:2]
        self.view.create_rectangle(x + left + 1, y + top + 1, x + right - 2, y + down - 2, outline=color, width=self.px(3))

    # -- mouse
    def cell_at(self, x: int, y: int) -> int:
        left, top, width, height = self.shown
        x, y = (x - left) / width, (y - top) / height
        return next((index for index, box in enumerate(self.boxes) if box[0] <= x < box[2] and box[1] <= y < box[3]), -1)

    def line_at(self, event):
        left, top, width, height = self.shown
        for axis, place, begin, end in engine.lines(self.boxes) if len(self.boxes) > 1 else ():
            along, across = ((event.y - top) / height, event.x - left - place * width) if axis == 0 else ((event.x - left) / width, event.y - top - place * height)
            if abs(across) <= self.px(7) and begin <= along <= end:
                return axis, place
        return None

    def hover(self, event) -> None:
        line = self.line_at(event) if self.slots else None
        self.view.configure(cursor=("sb_h_double_arrow" if line[0] == 0 else "sb_v_double_arrow") if line else
                            "fleur" if self.slots and self.cell_at(event.x, event.y) >= 0 else "hand2" if not self.slots else "")

    def press(self, event) -> None:
        self.view.focus_set()
        if not self.slots:
            self.choose()
            return
        line = self.line_at(event)
        if line:
            self.drag = ("linha", *line)
            return
        found = self.cell_at(event.x, event.y)
        if found != self.chosen:
            self.chosen = found
            self.sync()
        if found >= 0:
            self.drag = ("foto", found, (event.x, event.y), self.slots[found], (event.x, event.y))

    def move(self, event) -> None:
        if self.drag is None:
            return
        if self.drag[0] == "linha":
            _what, axis, place = self.drag
            left, top, width, height = self.shown
            self.boxes, place = engine.push(self.boxes, axis, place, (event.x - left) / width if axis == 0 else (event.y - top) / height)
            self.drag = ("linha", axis, place)
        else:
            _what, index, start, slot, _spot = self.drag
            wide, tall = engine.view_of(self.small[slot.photo].size, self.room(index), slot)
            room = self.room(index)
            moved = replace(slot, x=slot.x - (event.x - start[0]) / room[0] * wide, y=slot.y - (event.y - start[1]) / room[1] * tall)
            over = self.cell_at(event.x, event.y)
            self.slots[index] = engine.settle(moved, self.small[slot.photo].size, room) if over in (index, -1) else slot
            self.drag = ("foto", index, start, slot, (event.x, event.y))
        self.request()

    def release(self, event) -> None:
        drag, self.drag = self.drag, None
        if drag and drag[0] == "foto":
            index, over = drag[1], self.cell_at(event.x, event.y)
            if over not in (index, -1):
                first, second = drag[3], self.slots[over]
                self.slots[index], self.slots[over] = replace(second, x=.5, y=.5), replace(first, x=.5, y=.5)
                self.chosen = over
        self.request()

    def wheel(self, event) -> str:
        found = self.cell_at(event.x, event.y) if self.slots else -1
        if found >= 0:
            if found != self.chosen:
                self.chosen = found
                self.sync()
            self.closer(1.08 ** (event.delta / 120))
        return "break"

    # -- fim
    def finish(self) -> None:
        if len(self.slots) < 2 or self.busy:
            return
        photos, slots, boxes, looks, files = list(self.photos), list(self.slots), list(self.boxes), self.looks(), list(self.files)
        size, done = engine.size_of(self.shape.get(), engine.EDGE), self.done
        self.close()
        done(lambda: engine.render(photos, slots, boxes, size, **looks), files)

    def close(self) -> None:
        self.closed = True
        if self.pending is not None:
            self.top.after_cancel(self.pending)
            self.pending = None
        self.top.destroy()
        self.photos, self.small = [], []
