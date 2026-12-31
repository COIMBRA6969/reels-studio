"""Janela para escolher a letra: cada linha aparece escrita na própria letra. Um clique já mostra na foto."""
from __future__ import annotations

from pathlib import Path
import tkinter as tk
from tkinter import filedialog, ttk

from PIL import Image, ImageDraw, ImageFont, ImageTk

import reels_fonts
import reels_prefs
import reels_sheet
import reels_theme as theme

RECENT = 6


class FontWindow:
    """``pick(nome)`` é chamado a cada clique, para a pessoa ver o resultado antes de fechar."""

    def __init__(self, parent, root, now: str, sample: str, pick, extra: dict | None = None):
        self.root, self.pick, self.chosen = Path(root), pick, now
        self.sample = next((line.strip() for line in sample.splitlines() if line.strip()), "")[:22]
        self.extra = extra or {}  # nomes curtos que o app já usava -> arquivo
        folder = self.root / "Filtros" / "Letras"
        if folder not in reels_fonts.folders:
            reels_fonts.folders.insert(0, folder)
        px = self.px = lambda value: theme.px(parent, value)
        top = self.top = reels_sheet.Sheet(parent, side=True)
        top.withdraw()
        theme.window(top, "Escolher a letra")
        top.configure(bg=theme.BG)
        head = tk.Frame(top, bg=theme.BG)
        head.pack(fill="x", padx=px(14), pady=(px(12), px(8)))
        tk.Label(head, text="Procurar", bg=theme.BG, fg=theme.TEXT, font=theme.BODY).pack(side="left", padx=(0, px(8)))
        self.text = tk.StringVar(master=top)
        self.entry = ttk.Entry(head, textvariable=self.text, font=theme.BODY)
        self.entry.pack(side="left", fill="x", expand=True)
        self.text.trace_add("write", lambda *_args: self.show())
        foot = tk.Frame(top, bg=theme.BG)
        foot.pack(side="bottom", fill="x", padx=px(14), pady=(px(8), px(12)))
        bring = ttk.Button(foot, text="Trazer do computador…", command=self.bring, style="Bg.Ghost.TButton")
        bring.pack(side="left")
        theme.tooltip(bring, "Para usar uma letra que você baixou (arquivo TTF ou OTF).")
        find = ttk.Button(foot, text="Achar por uma foto…", command=self.by_photo, style="Bg.TButton")
        find.pack(side="left", padx=(px(8), 0))
        theme.tooltip(find, "Viu uma letra bonita? Mostre a foto e o app procura, baixa e instala uma igual ou parecida.")
        ttk.Button(foot, text="Pronto", command=top.destroy, style="Bg.Primary.TButton").pack(side="right")
        self.told = tk.StringVar(master=top)
        tk.Label(top, textvariable=self.told, bg=theme.BG, fg=theme.MUTED, font=theme.BODY, anchor="w", justify="left",
                 wraplength=px(500)).pack(side="bottom", fill="x", padx=px(14))
        body = tk.Frame(top, bg=theme.BG)
        body.pack(fill="both", expand=True, padx=px(14))
        self.row = px(44)
        self.view = tk.Canvas(body, bg=theme.CARD, highlightthickness=0, cursor="hand2", width=px(500), height=self.row * 9)
        bar = ttk.Scrollbar(body, orient="vertical", command=self.scroll)
        self.view.configure(yscrollcommand=bar.set, yscrollincrement=1)
        bar.pack(side="right", fill="y")
        self.view.pack(side="left", fill="both", expand=True)
        self.images: dict = {}
        self.items: list[str] = []
        self.view.bind("<Configure>", lambda _event: self.arrange())
        self.view.bind("<MouseWheel>", self.wheel)
        self.view.bind("<Button-1>", self.click)
        self.view.bind("<Double-1>", lambda _event: top.destroy())
        for key, step in (("<Down>", 1), ("<Up>", -1)):
            top.bind(key, lambda _event, step=step: self.step(step))
        top.bind("<Return>", lambda _event: top.destroy())
        top.bind("<Escape>", lambda _event: top.destroy())
        self.show()
        theme.fit(top, parent=parent)
        top.deiconify()
        self.reveal()
        self.entry.focus_set()

    def files(self) -> dict:
        return {**self.extra, **reels_fonts.every()}

    def recent(self) -> list[str]:
        try:
            names = reels_prefs.get(self.root, "letras_usadas").split("|")
        except (KeyError, ValueError):
            names = []
        return [name for name in names if name in self.files()][:RECENT]

    def show(self) -> None:
        words, files = self.text.get().casefold().split(), self.files()
        first = [] if words else self.recent()
        self.items = [*first, *(name for name in files if name not in first and all(word in name.casefold() for word in words))]
        self.told.set("" if self.items else "Nenhuma letra com esse nome.")
        self.view.yview_moveto(0)
        self.arrange()

    def arrange(self) -> None:
        self.images = {}  # a largura pode ter mudado
        self.view.configure(scrollregion=(0, 0, 10, max(len(self.items) * self.row, self.view.winfo_height())))
        self.paint()

    def line(self, name: str) -> ImageTk.PhotoImage:
        px, width = self.px, max(80, self.view.winfo_width())
        room, image = round(width * .62) - px(14), Image.new("RGB", (width, self.row - 1), theme.CARD)
        draw, text, size = ImageDraw.Draw(image), self.sample or name, px(21)
        try:
            font = ImageFont.truetype(str(self.files()[name]), size)
            while size > px(9) and font.getlength(text) > room:
                size -= 1
                font = font.font_variant(size=size)
            draw.text((px(14), self.row / 2), text, font=font, fill=theme.TEXT, anchor="lm")
        except (OSError, ValueError, KeyError):
            pass
        return ImageTk.PhotoImage(image, master=self.top)

    def paint(self) -> None:
        """Só as linhas à vista: abrir todas as letras de uma vez pesaria."""
        view, px = self.view, self.px
        view.delete("all")
        first, last = int(view.canvasy(0)) // self.row, int(view.canvasy(view.winfo_height())) // self.row + 1
        used, width = {}, view.winfo_width()
        for index in range(max(0, first), min(last, len(self.items))):
            name = self.items[index]
            image = used[name] = self.images.get(name) or self.line(name)
            top = index * self.row
            view.create_image(0, top, anchor="nw", image=image)
            view.create_text(width - px(12), top + self.row / 2, text=name, anchor="e", fill=theme.MUTED, font=(theme.FONT, 8), width=round(width * .34),
                             justify="right")
            view.create_line(0, top + self.row - 1, width, top + self.row - 1, fill=theme.BG)
            if name == self.chosen:
                view.create_rectangle(1, top + 1, width - 2, top + self.row - 3, outline=theme.ACCENT_MARK, width=2)
        self.images = used

    def reveal(self) -> None:
        if self.chosen in self.items:
            top, high = self.items.index(self.chosen) * self.row, self.view.winfo_height()
            if not self.view.canvasy(0) <= top <= self.view.canvasy(high) - self.row:
                self.view.yview_moveto(max(0, top - high / 2) / max(1, len(self.items) * self.row))
        self.paint()

    def scroll(self, *args) -> None:
        self.view.yview(*args)
        self.paint()

    def wheel(self, event) -> str:
        self.view.yview_scroll(-event.delta * self.row // 60, "units")
        self.paint()
        return "break"

    def click(self, event) -> None:
        index = int(self.view.canvasy(event.y)) // self.row
        if 0 <= index < len(self.items):
            self.take(self.items[index])

    def step(self, step: int) -> str:
        if self.items:
            index = self.items.index(self.chosen) + step if self.chosen in self.items else 0
            self.take(self.items[min(max(index, 0), len(self.items) - 1)])
        return "break"

    def take(self, name: str) -> None:
        self.chosen = name
        reels_prefs.put(self.root, "letras_usadas", "|".join([name, *(item for item in self.recent() if item != name)][:RECENT]))
        self.reveal()
        self.pick(name)

    def by_photo(self) -> None:
        from reels_font_photo import FontPhotoWindow
        self.finder = FontPhotoWindow(self.top, self.root, self.found)

    def found(self, name: str) -> None:
        self.images = {}
        self.text.set("")
        self.show()
        self.take(name)
        self.told.set(f"Letra “{name}” instalada e em uso.")

    def bring(self) -> None:
        names = filedialog.askopenfilenames(parent=self.top, title="Escolha a letra", filetypes=(("Letras", "*.ttf *.otf *.ttc"),))
        if not names:
            return
        try:
            made, wrong = reels_fonts.bring(names, self.root / "Filtros" / "Letras")
        except OSError:
            self.told.set("Não consegui copiar a letra. Confira se há espaço no disco.")
            return
        self.images = {}
        self.text.set("")
        self.show()
        if made:
            self.take(made[0])
        self.told.set((f"Letra “{made[0]}” pronta. " if made else "") + (f"Não serve: {', '.join(wrong[:3])}. Esse arquivo não tem as letras do português."
                                                                      if wrong else ""))
