"""Janela "Achar letra por uma foto": mostra as palavras achadas, a pessoa clica numa, e as letras parecidas aparecem prontas para baixar."""
from __future__ import annotations

from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Thread
import tkinter as tk
from tkinter import filedialog, ttk

from PIL import Image, ImageDraw, ImageTk

import reels_font_find as finder
import reels_sheet
import reels_theme as theme

TYPES = (("Fotos", "*.jpg *.jpeg *.png *.webp *.bmp *.heic *.heif *.avif"),)


class FontPhotoWindow:
    """``done(nome)`` recebe o nome da letra já instalada no app."""

    def __init__(self, parent, root, done):
        self.root, self.done = Path(root), done
        self.photo, self.words, self.chosen, self.drag, self.matches = None, [], None, None, []
        self.busy = self.closed = False
        self.events: SimpleQueue = SimpleQueue()
        px = self.px = lambda value: theme.px(parent, value)
        top = self.top = reels_sheet.Sheet(parent)
        top.withdraw()
        theme.window(top, "Achar letra por uma foto")
        top.configure(bg=theme.BG)
        head = tk.Frame(top, bg=theme.BG)
        head.pack(fill="x", padx=px(14), pady=(px(12), px(8)))
        self.open_button = ttk.Button(head, text="Escolher foto", command=self.pick_file, style="Bg.Primary.TButton")
        self.open_button.pack(side="left")
        self.link_button = ttk.Button(head, text="Colar link", command=self.paste, style="Bg.TButton")
        self.link_button.pack(side="left", padx=px(8))
        self.told = tk.StringVar(master=top, value="Escolha uma foto ou print em que apareça a letra que você quer.")
        tk.Label(top, textvariable=self.told, bg=theme.BG, fg=theme.TEXT, font=theme.BODY, anchor="w", justify="left", wraplength=px(860)).pack(
            side="bottom", fill="x", padx=px(14), pady=(px(6), px(12)))
        right = tk.Frame(top, bg=theme.BG, width=px(330))
        right.pack(side="right", fill="y", padx=(px(6), px(14)))
        right.pack_propagate(False)
        tk.Label(right, text="O que está escrito?", bg=theme.BG, fg=theme.TEXT, font=theme.BOLD, anchor="w").pack(fill="x", pady=(0, px(4)))
        self.text = tk.StringVar(master=top)
        self.entry = ttk.Entry(right, textvariable=self.text, font=theme.BODY)
        self.entry.pack(fill="x")
        self.entry.bind("<Return>", lambda _event: self.search())
        self.go = ttk.Button(right, text="Procurar letra", command=self.search, style="Bg.Primary.TButton")
        self.go.pack(fill="x", pady=px(8))
        self.bar = ttk.Progressbar(right, maximum=100)
        self.row = px(46)
        self.list = tk.Canvas(right, bg=theme.CARD, highlightthickness=0, cursor="hand2", height=self.row * 8)
        self.list.pack(fill="both", expand=True)
        self.list.bind("<Button-1>", self.take)
        self.view = tk.Canvas(top, bg="black", highlightthickness=0, width=px(540), height=px(480), cursor="crosshair")
        self.view.pack(side="left", fill="both", expand=True, padx=(px(14), px(6)))
        for event, action in (("<Configure>", lambda _event: self.paint()), ("<Button-1>", self.press), ("<B1-Motion>", self.move), ("<ButtonRelease-1>", self.release)):
            self.view.bind(event, action)
        top.bind("<Escape>", lambda _event: self.close())
        top.protocol("WM_DELETE_WINDOW", self.close)
        top.take = lambda photos, _videos, _sounds: bool(photos) and (self.open(lambda: photos[0]) or True)
        self.sync()
        theme.fit(top, parent=parent)
        top.deiconify()
        self.poll()

    def sync(self) -> None:
        for button, ready in ((self.open_button, True), (self.link_button, True), (self.go, self.chosen is not None)):
            button.state(["!disabled" if ready and not self.busy else "disabled"])

    # -- trabalhos
    def work(self, kind: str, message: str, action) -> None:
        if self.busy:
            return
        self.busy = True
        self.told.set(message)
        self.sync()
        events = self.events

        def run() -> None:
            try:
                events.put((kind, action()))
            except Exception as error:
                events.put(("erro", str(error) if isinstance(error, (ValueError, RuntimeError)) else "Não consegui concluir. Tente de novo."))
        Thread(target=run, daemon=True).start()

    def poll(self) -> None:
        if self.closed:
            return
        try:
            while True:
                kind, value = self.events.get_nowait()
                if kind == "parte":
                    self.bar.configure(value=value * 100)
                    continue
                self.busy = False
                self.bar.pack_forget()
                if kind == "erro":
                    self.told.set(value)
                elif kind == "foto":
                    self.photo, self.words = value
                    self.chosen, self.matches = None, []
                    self.text.set("")
                    self.told.set("Clique na palavra que tem a letra que você quer. Se ela não estiver marcada, arraste o mouse em volta dela."
                                  if self.words else "Não achei palavras sozinho. Arraste o mouse em volta da palavra e escreva o que está escrito.")
                    self.paint()
                    self.show()
                elif kind == "achou":
                    self.matches = value
                    self.told.set("Clique na mais parecida para baixar e usar." if value and value[0].score > .55 else
                                  "Não achei uma igual. Estas são as mais próximas. Confira se o texto ao lado está certo.")
                    self.show()
                elif kind == "baixou":
                    self.sync()
                    done, name = self.done, value
                    self.close()
                    done(name)
                    return
                self.sync()
        except Empty:
            pass
        self.top.after(60, self.poll)

    def pick_file(self) -> None:
        name = filedialog.askopenfilename(parent=self.top, title="Escolha a foto com a letra", filetypes=TYPES)
        if name:
            self.open(lambda: Path(name))

    def paste(self) -> None:
        from reels_photo_link import PhotoLinkError, address_from, fetch
        try:
            text = self.top.clipboard_get().strip()
            address_from(text)
        except tk.TclError:
            self.told.set("Copie primeiro o link da foto e clique de novo.")
        except PhotoLinkError as error:
            self.told.set(str(error))
        else:
            self.open(lambda: fetch(self.root, text)[0])

    def open(self, find) -> None:
        def run():
            from reels_photos import read_photo
            photo = read_photo(find(), max_edge=2400)
            try:
                words = finder.read_words(photo)
            except finder.FontError:
                words = []
            return photo, [word for word in words if any(letter.isalnum() for letter in word.text)]
        self.work("foto", "Lendo as palavras da foto…", run)

    def search(self) -> None:
        text = " ".join(self.text.get().split())
        if self.chosen is None or self.busy:
            return
        if not text:
            self.told.set("Escreva ao lado o que está escrito na foto, igualzinho.")
            self.entry.focus_set()
            return
        word, photo, events = finder.Word(text, self.chosen), self.photo, self.events
        self.bar.configure(value=0)
        self.bar.pack(fill="x", pady=(0, self.px(6)), before=self.list)
        self.work("achou", "Comparando com mais de 500 letras…", lambda: finder.look_for(photo, [word], 8, lambda value: events.put(("parte", value))))

    def take(self, event) -> None:
        index = event.y // self.row
        if self.busy or not 0 <= index < len(self.matches):
            return
        match = self.matches[index]
        self.work("baixou", f"Baixando a letra “{match.name}”…", lambda: finder.download(match, self.root / "Filtros" / "Letras"))

    # -- desenho
    def show(self) -> None:
        self.list.delete("all")
        self.images = []
        width, px = max(200, self.list.winfo_width()), self.px
        text = " ".join(self.text.get().split())[:24]
        for index, match in enumerate(self.matches):
            image = Image.new("RGB", (width, self.row - 1), theme.CARD)
            try:
                size = px(22)
                font = finder.sample(match.file, size)
                while size > px(9) and font.getlength(text) > width - px(24):
                    size -= 1
                    font = finder.sample(match.file, size)
                ImageDraw.Draw(image).text((px(12), self.row * .38), text, font=font, fill=theme.TEXT, anchor="lm")
            except (OSError, ValueError, KeyError):
                pass
            self.images.append(ImageTk.PhotoImage(image, master=self.top))
            top = index * self.row
            self.list.create_image(0, top, anchor="nw", image=self.images[-1])
            self.list.create_text(px(12), top + self.row - px(9), text=match.name, anchor="w", fill=theme.MUTED, font=(theme.FONT, 8))
            self.list.create_line(0, top + self.row - 1, width, top + self.row - 1, fill=theme.BG)

    def paint(self) -> None:
        view = self.view
        view.delete("all")
        width, height = view.winfo_width(), view.winfo_height()
        if self.photo is None or width < 40:
            return
        self.scale = min(width / self.photo.width, height / self.photo.height, 2)
        size = max(1, round(self.photo.width * self.scale)), max(1, round(self.photo.height * self.scale))
        self.left, self.up = (width - size[0]) // 2, (height - size[1]) // 2
        self.picture = ImageTk.PhotoImage(self.photo.resize(size, Image.Resampling.BILINEAR, reducing_gap=2), master=self.top)
        view.create_image(self.left, self.up, anchor="nw", image=self.picture)
        for word in self.words:
            self.frame(word.box, "#51cf66", 1)
        if self.chosen is not None:
            self.frame(self.chosen, theme.ACCENT_MARK, self.px(3))

    def frame(self, box, color, wide) -> None:
        self.view.create_rectangle(self.left + box[0] * self.scale - 2, self.up + box[1] * self.scale - 2, self.left + box[2] * self.scale + 2,
                                   self.up + box[3] * self.scale + 2, outline=color, width=wide)

    def at(self, event) -> tuple[float, float]:
        return (min(max((event.x - self.left) / self.scale, 0), self.photo.width), min(max((event.y - self.up) / self.scale, 0), self.photo.height))

    def press(self, event) -> None:
        if self.photo is None:
            self.pick_file()
        elif not self.busy:
            self.drag = self.at(event)

    def move(self, event) -> None:
        if self.drag is not None:
            x, y = self.at(event)
            self.chosen = (min(x, self.drag[0]), min(y, self.drag[1]), max(x, self.drag[0]), max(y, self.drag[1]))
            self.paint()

    def release(self, event) -> None:
        if self.drag is None:
            return
        start, self.drag = self.drag, None
        x, y = self.at(event)
        if abs(x - start[0]) * self.scale < 6 and abs(y - start[1]) * self.scale < 6:
            word = next((word for word in self.words if word.box[0] <= x <= word.box[2] and word.box[1] <= y <= word.box[3]), None)
            self.chosen = word and word.box
            if word:
                self.text.set(word.text)
        else:
            inside = [word for word in self.words if self.chosen[0] <= (word.box[0] + word.box[2]) / 2 <= self.chosen[2]
                      and self.chosen[1] <= (word.box[1] + word.box[3]) / 2 <= self.chosen[3]]
            self.text.set(" ".join(word.text for word in inside))
        if self.chosen is not None:
            self.told.set("Confira se o texto ao lado está igual ao da foto e clique em Procurar letra.")
            self.entry.focus_set()
        self.paint()
        self.sync()

    def close(self) -> None:
        self.closed = True
        finder.free()
        self.top.destroy()
