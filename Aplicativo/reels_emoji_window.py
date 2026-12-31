"""Janela para escolher uma figurinha: por assunto, por busca, com tom de pele e as usadas por último."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from PIL import ImageTk

import reels_emoji
import reels_prefs
import reels_sheet
import reels_theme as theme

GROUPS = {"Carinhas": "😀", "Pessoas": "👋", "Natureza": "🐶", "Comida": "🍕", "Lugares": "🚗", "Festa e esporte": "🎉",
          "Objetos": "💡", "Símbolos": "❤️", "Bandeiras": "🇧🇷"}
RECENT = 24


class EmojiWindow:
    def __init__(self, parent, root, pick):
        self.root, self.pick = root, pick
        px = self.px = lambda value: theme.px(parent, value)
        top = self.top = reels_sheet.Sheet(parent, side=True)
        top.withdraw()
        theme.window(top, "Escolher figurinha")
        top.configure(bg=theme.BG)
        head = tk.Frame(top, bg=theme.BG)
        head.pack(fill="x", padx=px(14), pady=(px(12), px(6)))
        self.text = tk.StringVar(master=top)
        tk.Label(head, text="Procurar", bg=theme.BG, fg=theme.TEXT, font=theme.BODY).pack(side="left", padx=(0, px(8)))
        self.entry = ttk.Entry(head, textvariable=self.text, font=theme.BODY)
        self.entry.pack(side="left", fill="x", expand=True)
        self.text.trace_add("write", lambda *_args: self.show())
        self.cell = px(46)
        self.images: dict = {}
        self.small: list = []
        row = tk.Frame(top, bg=theme.BG)
        row.pack(fill="x", padx=px(10))
        self.group = tk.StringVar(master=top, value="recentes")
        self.group_buttons = {}
        for name, emoji in (("Usadas", "🕘"), *GROUPS.items()):
            key = "recentes" if name == "Usadas" else name
            image = ImageTk.PhotoImage(reels_emoji.fit(emoji, px(22)), master=top)
            self.small.append(image)
            button = tk.Label(row, image=image, bg=theme.BG, cursor="hand2", padx=px(6), pady=px(6))
            button.pack(side="left", expand=True, fill="x")
            button.bind("<Button-1>", lambda _event, key=key: self.choose(key))
            theme.tooltip(button, "Usadas por último" if key == "recentes" else name)
            self.group_buttons[key] = button
        body = tk.Frame(top, bg=theme.BG)
        body.pack(fill="both", expand=True, padx=px(14), pady=px(6))
        self.view = tk.Canvas(body, bg=theme.BG, highlightthickness=0, cursor="hand2", width=self.cell * 9, height=self.cell * 7)
        bar = ttk.Scrollbar(body, orient="vertical", command=self.scroll)
        self.view.configure(yscrollcommand=bar.set, yscrollincrement=1)
        bar.pack(side="right", fill="y")
        self.view.pack(side="left", fill="both", expand=True)
        foot = tk.Frame(top, bg=theme.BG)
        foot.pack(fill="x", padx=px(14), pady=(0, px(12)))
        self.name = tk.StringVar(master=top, value="")
        tk.Label(foot, textvariable=self.name, bg=theme.BG, fg=theme.MUTED, font=theme.BODY, anchor="w").pack(side="left", fill="x", expand=True)
        self.tone = self.saved("figurinha_tom", "")
        for tone in reels_emoji.TONES:
            image = ImageTk.PhotoImage(reels_emoji.fit(reels_emoji.toned("✋", tone), px(20)), master=top)
            self.small.append(image)
            button = tk.Label(foot, image=image, bg=theme.BG, cursor="hand2", padx=px(3), pady=px(3))
            button.pack(side="left")
            button.bind("<Button-1>", lambda _event, tone=tone: self.set_tone(tone))
            theme.tooltip(button, "Cor da pele")
            self.group_buttons[("tom", tone)] = button
        self.view.bind("<Configure>", lambda _event: self.arrange())
        self.view.bind("<MouseWheel>", self.wheel)
        self.view.bind("<Button-1>", self.click)
        self.view.bind("<Motion>", self.hover)
        self.entry.bind("<Return>", lambda _event: self.items and self.take(0))
        top.bind("<Escape>", lambda _event: top.destroy())
        self.items: list[tuple[str, str]] = []
        self.choose("recentes" if self.recent() else "Carinhas")
        theme.fit(top, parent=parent)
        top.deiconify()
        self.entry.focus_set()

    # -- guardado entre uma vez e outra
    def saved(self, name: str, default):
        try:
            return reels_prefs.get(self.root, name)
        except (KeyError, ValueError):
            return default

    def recent(self) -> list[str]:
        return [item for item in self.saved("figurinhas_usadas", "").split() if reels_emoji.has(item)][:RECENT]

    # -- lista
    def choose(self, key: str) -> None:
        self.group.set(key)
        if self.text.get():
            self.text.set("")  # chama show()
        else:
            self.show()

    def set_tone(self, tone: str) -> None:
        self.tone = tone
        reels_prefs.put(self.root, "figurinha_tom", tone)
        self.show(keep=True)

    def show(self, keep: bool = False) -> None:
        text, key = self.text.get().strip(), self.group.get()
        if text:
            found = reels_emoji.search(text)
        elif key == "recentes":
            titles = {reels_emoji.key(emoji): name for _group, emoji, name, _words in reels_emoji.names()}
            found = [(emoji, titles.get(reels_emoji.key(emoji), "")) for emoji in self.recent()]
        else:
            found = [(emoji, name) for group, emoji, name, _words in reels_emoji.names() if group == key]
        self.items = found if key == "recentes" and not text else [(reels_emoji.toned(emoji, self.tone), name) for emoji, name in found]
        for name, button in self.group_buttons.items():
            chosen = name == ("tom", self.tone) or (name == key and not text)
            button.configure(bg=theme.CARD if chosen else theme.BG)
        self.name.set("" if self.items else "Nada com esse nome. Tente outra palavra." if text else "As que você usar aparecem aqui.")
        if not keep:
            self.view.yview_moveto(0)
        self.arrange()

    def arrange(self) -> None:
        self.columns = max(1, self.view.winfo_width() // self.cell)
        rows = -(-len(self.items) // self.columns)
        self.view.configure(scrollregion=(0, 0, self.columns * self.cell, max(rows * self.cell, self.view.winfo_height())))
        self.paint()

    def paint(self) -> None:
        """Desenha só as que estão à vista: são quase duas mil."""
        view, cell = self.view, self.cell
        view.delete("all")
        first = max(0, int(view.canvasy(0)) // cell) * self.columns
        last = (int(view.canvasy(view.winfo_height())) // cell + 1) * self.columns
        used = {}
        for index in range(first, min(last, len(self.items))):
            emoji = self.items[index][0]
            image = self.images.get(emoji)
            if image is None:
                made = reels_emoji.fit(emoji, round(cell * .74))
                if made is None:
                    continue
                image = ImageTk.PhotoImage(made, master=self.top)
            used[emoji] = image
            view.create_image((index % self.columns + .5) * cell, (index // self.columns + .5) * cell, image=image)
        self.images = used

    def scroll(self, *args) -> None:
        self.view.yview(*args)
        self.paint()

    def wheel(self, event) -> str:
        self.view.yview_scroll(-event.delta * self.cell // 80, "units")
        self.paint()
        return "break"

    def spot(self, event) -> int | None:
        column, row = event.x // self.cell, int(self.view.canvasy(event.y)) // self.cell
        index = row * self.columns + column
        return index if 0 <= column < self.columns and 0 <= index < len(self.items) else None

    def hover(self, event) -> None:
        index = self.spot(event)
        if index is not None:
            self.name.set(self.items[index][1].capitalize())

    def click(self, event) -> None:
        index = self.spot(event)
        if index is not None:
            self.take(index)

    def take(self, index: int) -> None:
        emoji = self.items[index][0]
        reels_prefs.put(self.root, "figurinhas_usadas", " ".join([emoji, *(item for item in self.recent() if item != emoji)][:RECENT]))
        self.top.destroy()
        self.pick(emoji)
