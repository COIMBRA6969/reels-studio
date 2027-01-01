"""Modo Fácil e modo Expert do "Editar foto" e do "Cortar vídeo": o mesmo editor, mostrando só o básico ou tudo."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

import reels_prefs
import reels_theme as theme

PREF, MENU = "modo_tela", "menu"


class Modes:
    """Quem usa tem ``studio``, ``tab``, ``show_tab()`` e chama ``start_modes()`` antes de montar a tela."""

    def start_modes(self) -> None:
        self.expert: list[tuple[tk.Frame, tk.Frame]] = []
        self.easy = reels_prefs.get(self.studio.root, PREF) == "facil"

    def only_expert(self, parent) -> tk.Frame:
        """Um lugar dentro de ``parent`` que some no modo Fácil."""
        spot = tk.Frame(parent, bg=theme.BG, height=1)
        spot.pack(fill="x")
        inner = tk.Frame(spot, bg=theme.BG)
        self.expert.append((spot, inner))
        return inner

    def draw_mode(self, parent) -> None:
        px = self.studio.px
        box = tk.Frame(parent, bg=theme.BG)
        box.pack(side="left", padx=(px(12), 0))
        self.mode = tk.StringVar(master=parent, value="facil" if self.easy else "expert")
        for value, name, tip in (("facil", "Fácil", "Só o principal, para quem não sabe editar."),
                                 ("expert", "Expert", "Mostra todas as ferramentas.")):
            made = ttk.Radiobutton(box, text=name, value=value, variable=self.mode, command=self.pick_mode, style="Bg.Segment.TRadiobutton")
            made.pack(side="left", padx=(0, px(2)))
            theme.tooltip(made, tip)

    def draw_back(self, parent) -> None:
        """A linha "← Voltar", que fica no lugar das abas no modo Fácil."""
        self.back_row = tk.Frame(parent, bg=theme.BG)
        self.studio.button(self.back_row, "← Voltar às opções", lambda: (self.tab.set(MENU), self.show_tab()), style="Bg.TButton").pack(fill="x")

    def draw_menu(self, panel, first: str, items, hint: str, button) -> None:
        """Os botões grandes do modo Fácil. ``items``: (nome, explicação, aba que abre ou "", ação ou None)."""
        px = self.studio.px
        self.studio.label(panel, first, bg=theme.BG, bold=True).pack(fill="x", pady=(0, px(6)))
        for index, (name, tip, tab, action) in enumerate(items):
            made = button(panel, name, lambda tab=tab, action=action: self.from_menu(tab, action),
                          "Bg.Primary.TButton" if not index else "Bg.TButton")
            made.pack(fill="x", pady=(0, px(5)))
            theme.tooltip(made, tip)
        self.studio.flow(panel, hint, bg=theme.BG).pack(fill="x", pady=(px(4), 0))

    def from_menu(self, tab: str, action) -> None:
        if not self.ready():
            return
        if tab:
            self.tab.set(tab)
            self.show_tab()
        if action is not None:
            action()

    def pick_mode(self) -> None:
        easy = self.mode.get() == "facil"
        reels_prefs.put(self.studio.root, PREF, self.mode.get())
        for page in (self.studio.photo_page, self.studio.cutter):  # os dois editores ficam iguais
            if page is not None:
                page.easy = easy
                page.mode.set(self.mode.get())
                page.tab.set(MENU if easy else page.first_tab)
                page.apply_mode()
                page.show_tab()

    def apply_mode(self) -> None:
        for spot, inner in self.expert:
            if self.easy:
                inner.pack_forget()
                spot.configure(height=1)
            else:
                inner.pack(fill="x")

    def show_tabs(self, tabs, **pack) -> None:
        """Abas no Expert; no Fácil, só o "Voltar" quando uma opção está aberta."""
        tabs.pack_forget()
        self.back_row.pack_forget()
        if not self.easy:
            tabs.pack(**pack)
        elif self.tab.get() != MENU:
            self.back_row.pack(**pack)
