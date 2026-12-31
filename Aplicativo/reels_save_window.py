"""A pergunta "Como quer salvar?", igual na foto e nos vídeos. Lembra a última resposta de cada lugar."""
from __future__ import annotations

import json
import tkinter as tk
from tkinter import ttk

import reels_prefs
import reels_sheet
import reels_theme as theme


def last(root, place: str) -> dict:
    try:
        return dict(json.loads(reels_prefs.get(root, "salvar_como") or "{}").get(place, {}))
    except (ValueError, AttributeError, TypeError):
        return {}


def remember(root, place: str, chosen: dict) -> None:
    try:
        every = json.loads(reels_prefs.get(root, "salvar_como") or "{}")
    except ValueError:
        every = {}
    reels_prefs.put(root, "salvar_como", json.dumps({**(every if isinstance(every, dict) else {}), place: chosen}))


class SaveWindow:
    """``rows``: lista de (chave, título, {valor: nome}). O primeiro valor é o recomendado.

    ``note(escolhas)`` devolve a frase de baixo. ``done(escolhas)`` só é chamado ao clicar em salvar.
    ``alert``: (precisa de atenção?, texto) de um quadro de aviso, como o de IA.
    ``off(escolhas)`` devolve as chaves que não valem para aquela combinação (ex.: qualidade em PNG).
    """

    def __init__(self, parent, root, place: str, title: str, rows, done, *, action: str = "Salvar", note=lambda chosen: "",
                 off=lambda chosen: (), alert: tuple[bool, str] | None = None):
        self.root, self.place, self.done, self.note, self.off = root, place, done, note, off
        px = lambda value: theme.px(parent, value)
        top = self.top = reels_sheet.Sheet(parent)
        top.withdraw()
        top.transient(parent.winfo_toplevel())
        top.resizable(False, False)
        theme.window(top, title)
        foot = tk.Frame(top, bg=theme.BG)  # primeiro: em tela baixa, os botões nunca somem
        foot.pack(side="bottom", fill="x", padx=px(20), pady=(px(6), px(14)))
        page = tk.Frame(top, bg=theme.BG)
        page.pack(fill="both", expand=True, padx=px(20), pady=(px(12), 0))
        tk.Label(page, text="Como quer salvar?", bg=theme.BG, fg=theme.TEXT, font=(theme.FONT, 14, "bold"), anchor="w").pack(fill="x")
        before = last(root, place)
        self.values, self.choices = {}, {}
        for key, name, options in rows:
            tk.Label(page, text=name, bg=theme.BG, fg=theme.MUTED, font=theme.BODY, anchor="w").pack(fill="x", pady=(px(8), px(3)))
            variable = tk.StringVar(master=top, value=before.get(key) if before.get(key) in options else next(iter(options)))
            line = tk.Frame(page, bg=theme.BG)
            line.pack(fill="x")
            columns = min(3, len(options))
            self.values[key], self.choices[key] = variable, []
            for index, (value, text) in enumerate(options.items()):
                line.grid_columnconfigure(index % columns, weight=1, uniform="escolha")
                button = ttk.Radiobutton(line, text=text, value=value, variable=variable, command=self.changed, style="Bg.Segment.TRadiobutton")
                button.grid(row=index // columns, column=index % columns, sticky="nsew", padx=px(1), pady=px(1))
                self.choices[key].append(button)
        self.text = tk.StringVar(master=top)
        tk.Label(page, textvariable=self.text, bg=theme.BG, fg=theme.MUTED, font=theme.BODY, anchor="w", justify="left",
                 wraplength=px(400), height=2).pack(fill="x", pady=(px(8), px(6)))
        if alert is not None:
            box = tk.Frame(page, bg=theme.CARD)
            box.pack(fill="x", pady=(0, px(4)))
            tk.Frame(box, bg="#ffd43b" if alert[0] else "#51cf66", width=px(4)).pack(side="left", fill="y")
            tk.Label(box, text=alert[1], bg=theme.CARD, fg=theme.TEXT, font=theme.BODY, anchor="w", justify="left",
                     wraplength=px(375)).pack(side="left", fill="x", padx=px(10), pady=px(8))
        self.save = ttk.Button(foot, text=action, command=self.go, style="Primary.TButton")
        self.save.pack(side="right")
        ttk.Button(foot, text="Cancelar", command=top.destroy, style="Bg.Ghost.TButton").pack(side="right", padx=(0, px(8)))
        self.changed()
        top.bind("<Return>", lambda _event: self.go())
        top.bind("<Escape>", lambda _event: top.destroy())
        theme.fit(top, 440, parent=parent)
        top.deiconify()
        theme.dark_title(top, True)
        top.grab_set()
        self.save.focus_set()

    def chosen(self) -> dict:
        return {key: variable.get() for key, variable in self.values.items()}

    def changed(self) -> None:
        chosen = self.chosen()
        useless = self.off(chosen)
        for key, buttons in self.choices.items():
            for button in buttons:
                button.state(("disabled",) if key in useless else ("!disabled",))
        self.text.set(self.note(chosen))

    def go(self) -> None:
        chosen = self.chosen()
        remember(self.root, self.place, chosen)
        self.top.destroy()
        self.done(chosen)
