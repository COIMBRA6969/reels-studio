"""A fileira de ferramentas da direita, igual no "Editar foto" e no "Cortar vídeo"."""
from __future__ import annotations

import tkinter as tk

import reels_theme as theme


class Modes:
    """Quem usa tem ``studio``, ``tab`` e ``show_tab()``."""

    def draw_rail(self, side, parent, items, **pack) -> dict:
        """A fileira de desenhos com uma palavra embaixo, na beirada, sempre à vista; as opções abrem do lado.

        ``items``: {chave: (desenho, nome, título, frase)}. Devolve {chave: lugar das opções}, dentro de ``parent``.
        """
        px = self.studio.px
        rail = self.rail = tk.Frame(side, bg=theme.BG, width=px(74))
        rail.pack(side="right", fill="y", padx=(px(8), 0), **pack)
        rail.pack_propagate(False)
        self.rows, panels = {}, {}
        for key, (picture, name, title, about) in items.items():
            tile = tk.Frame(rail, bg=theme.BG, cursor="hand2", takefocus=True, highlightthickness=1,
                            highlightbackground=theme.BG, highlightcolor=theme.EDGE)
            tile.pack(fill="both", expand=True)
            middle = tk.Frame(tile, bg=theme.BG)
            middle.place(relx=.5, rely=.5, anchor="center")
            drawing = tk.Label(middle, bg=theme.BG, image=theme.icon(tile, picture, "TEXT", 20) or "", bd=0)
            drawing.pack()
            word = tk.Label(middle, text=name, bg=theme.BG, fg=theme.TEXT, font=theme.BODY, bd=0, pady=0)
            word.pack()
            for part in (tile, middle, drawing, word):
                part.bind("<Button-1>", lambda _event, key=key: self.open_row(key))
            tile.bind("<Return>", lambda _event, key=key: self.open_row(key))
            tile.bind("<Enter>", lambda _event, key=key: self.paint_row(key, True))
            tile.bind("<Leave>", lambda _event, key=key: self.paint_row(key))
            theme.tooltip(tile, about)
            self.rows[key] = tile, middle, drawing, word, picture
            panel = panels[key] = tk.Frame(parent, bg=theme.BG)
            self.studio.label(panel, title, size=12, bg=theme.BG, bold=True).pack(anchor="w")
            self.studio.flow(panel, about, bg=theme.BG).pack(fill="x", pady=(0, px(4)))
        rail.bind("<Configure>", lambda event: self.fit_rail(event.height))
        return panels

    def fit_rail(self, height: int) -> None:
        """Janela baixa: ficam só os desenhos, sem cortar nenhum."""
        small = height < len(self.rows) * self.studio.px(38)
        for _tile, _middle, _drawing, word, _picture in self.rows.values():
            word.pack_forget() if small else word.pack()

    def open_row(self, key: str) -> None:
        self.tab.set(key)
        self.show_tab()

    def paint_row(self, key: str, near: bool = False) -> None:
        tile, middle, drawing, word, picture = self.rows[key]
        opened = self.tab.get() == key
        ground = theme.RAISED if opened or near else theme.BG
        for part in (tile, middle, drawing, word):
            part.configure(bg=ground)
        tile.configure(highlightbackground=ground)
        word.configure(fg=theme.ACCENT_MARK if opened else theme.TEXT, font=theme.BOLD if opened else theme.BODY)
        drawing.configure(image=theme.icon(tile, picture, "ACCENT_MARK" if opened else "TEXT", 20) or "")

    def show_row(self, panels: dict, page) -> None:
        """Mostra as opções do assunto escolhido. ``page``: a ScrollPage onde elas ficam."""
        for key, panel in panels.items():
            if key == self.tab.get():
                panel.pack(fill="both", expand=True, padx=(0, self.studio.px(6)))
            else:
                panel.pack_forget()
            self.paint_row(key)
        page.canvas.yview_moveto(0)
