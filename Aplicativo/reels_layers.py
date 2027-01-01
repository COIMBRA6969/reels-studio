"""A lista de camadas do "Editar foto": o que está por cima aparece em cima. O olho esconde, a ordem muda com os botões."""
from __future__ import annotations

from dataclasses import replace
import tkinter as tk

from PIL import Image

import reels_theme as theme
import reels_tiles
from reels_stickers import KINDS, MAX_STICKERS, drawn

NAMES = {kind: name for name, kind in KINDS.items()} | {"emoji": "Emoji", "imagem": "Imagem"}
theme.GLYPHS.update(layers=0xE81E, unseen=0xED1A)
reels_tiles.LOOK.update({"Para cima": ("up", "Para cima"), "Para baixo": ("down", "Para baixo"), "Fazer uma cópia": ("copy", "Copiar"),
                         "Apagar camada": ("delete", "Apagar")})


class Layers:
    """Quem usa é a PhotoPage: tem ``state``, ``figure``, ``change`` e ``tools``."""

    def draw_layers(self, panel) -> None:
        px = self.studio.px
        self.layer_list = tk.Frame(panel, bg=theme.BG)
        self.layer_list.pack(fill="x", pady=(px(6), px(8)))
        self.layer_pictures, self.layer_key = [], None
        self.tools(panel, [("Para cima", lambda: self.move_layer(1)), ("Para baixo", lambda: self.move_layer(-1)),
                           ("Fazer uma cópia", self.copy_layer), ("Apagar camada", self.drop_figure)], 4)
        self.layer_tip = self.studio.flow(panel, "Clique numa camada para mexer nela na foto. O olho esconde sem apagar.", bg=theme.BG)
        self.layer_tip.pack(fill="x", pady=(px(8), 0))

    def show_layers(self) -> None:
        """Redesenha a lista só quando algo dela mudou."""
        state = self.state
        if self.tab.get() != "camadas":
            return
        key = None if state is None else (state.stickers, state.text, state.cut is not None and state.background.kind, id(state.base), self.figure,
                                          theme.MODE)
        if key == self.layer_key:
            return
        self.layer_key = key
        for child in self.layer_list.winfo_children():
            child.destroy()
        self.layer_pictures = []
        if state is None:
            return
        if state.text.content.strip():
            self.layer_row("letters", "Texto: " + " ".join(state.text.content.split())[:22], lambda: self.open_row("texto"))
        # "Esconder" vale antes de tudo o que é colado: fica embaixo na lista, como no desenho.
        for index in sorted(range(len(state.stickers)), key=lambda index: (state.stickers[index].kind != "esconder", index), reverse=True):
            item = state.stickers[index]
            side = self.studio.px(28)
            picture = "hide" if item.kind == "esconder" else drawn(item.kind, item.content, item.color, 0, side)
            self.layer_row(picture, NAMES.get(item.kind, "Figura"), lambda index=index: self.pick_layer(index), index)
        if state.cut is not None and state.background.kind:
            self.layer_row("person", "Pessoa recortada", lambda: self.open_row("fundo"))
            self.layer_row("image", "Fundo", lambda: self.open_row("fundo"))
        else:
            small = state.base.convert("RGB").copy()
            small.thumbnail((self.studio.px(36),) * 2, Image.Resampling.BILINEAR)
            self.layer_row(small, "Foto", lambda: self.open_row("ajustes"))

    def layer_row(self, picture, name: str, action, index: int = -1) -> None:
        px = self.studio.px
        chosen = index >= 0 and index == self.figure
        ground = theme.RAISED if chosen else theme.BG
        row = tk.Frame(self.layer_list, bg=ground, height=px(40), cursor="hand2")
        row.pack(fill="x", pady=(0, px(2)))
        row.pack_propagate(False)
        shown = index < 0 or self.state.stickers[index].shown
        if isinstance(picture, str):
            image = theme.icon(row, picture, "TEXT" if shown else "DISABLED", 20) or ""
        else:
            picture.thumbnail((px(36), px(32)), Image.Resampling.LANCZOS)
            image = theme.photo(row, picture)
            self.layer_pictures.append(image)
        cell = tk.Frame(row, bg=ground, width=px(46))
        cell.pack(side="left", fill="y")
        cell.pack_propagate(False)
        drawing = tk.Label(cell, image=image, bg=ground, bd=0)
        drawing.pack(expand=True)
        word = tk.Label(row, text=name, bg=ground, bd=0, anchor="w", font=theme.BOLD if chosen else theme.BODY,
                        fg=theme.ACCENT_MARK if chosen else theme.TEXT if shown else theme.DISABLED)
        word.pack(side="left", fill="x", expand=True)
        for part in (row, cell, drawing, word):
            part.bind("<Button-1>", lambda _event: action())
        if index >= 0:
            eye = tk.Label(row, image=theme.icon(row, "eye", "TEXT" if shown else "DISABLED", 18) or "", bg=ground, bd=0, padx=px(8), cursor="hand2")
            eye.pack(side="right", padx=px(8))
            eye.bind("<Button-1>", lambda _event: self.hide_layer(index))
            theme.tooltip(eye, "Esconder" if shown else "Mostrar")

    def pick_layer(self, index: int) -> None:
        if self.ready():
            self.figure = index
            self.load_controls()
            self.show_layers()
            self.request()

    def _layers(self, stickers, key: str) -> None:
        self.change(replace(self.state, stickers=tuple(stickers)), key)
        self.last_change = ("", 0.0)
        self.load_controls()
        self.show_layers()

    def hide_layer(self, index: int) -> None:
        if self.ready() and index < len(self.state.stickers):
            stickers = list(self.state.stickers)
            stickers[index] = replace(stickers[index], shown=not stickers[index].shown)
            self._layers(stickers, "olho")

    def move_layer(self, way: int) -> None:
        """Troca de lugar com a camada vizinha do mesmo tipo (o "Esconder" fica sempre por baixo)."""
        stickers = list(self.state.stickers) if self.ready() else []
        if not 0 <= self.figure < len(stickers):
            self.status.set("Clique primeiro numa camada.")
            return
        group = [index for index, item in enumerate(stickers) if (item.kind == "esconder") == (stickers[self.figure].kind == "esconder")]
        place = group.index(self.figure) + way
        if 0 <= place < len(group):
            other = group[place]
            stickers[self.figure], stickers[other] = stickers[other], stickers[self.figure]
            self.figure = other
            self._layers(stickers, "ordem")

    def copy_layer(self) -> None:
        stickers = list(self.state.stickers) if self.ready() else []
        if not 0 <= self.figure < len(stickers):
            self.status.set("Clique primeiro numa camada.")
        elif len(stickers) >= MAX_STICKERS:
            self.status.set(f"Já são {MAX_STICKERS} figuras. Tire uma para pôr outra.")
        else:
            item = stickers[self.figure]
            self.figure += 1
            stickers.insert(self.figure, replace(item, x=min(1.0, item.x + .05), y=min(1.0, item.y + .05)))
            self._layers(stickers, "copia")
