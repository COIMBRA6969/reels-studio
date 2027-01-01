"""Aba Configurações: ajustes que valem para todos os vídeos, guardados entre uma abertura e outra."""

from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
from threading import Thread
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import reels_keys
import reels_logo
import reels_versao
import reels_overlay
import reels_places
import reels_prefs
import reels_theme as theme
from reels_caption_options import COLOR_CHOICES, FONT_CHOICES, POSITION_CHOICES, SIZE_CHOICES, CaptionOptions

FILE = reels_prefs.FILE
SWITCHES = ("match_caption_style", "review_captions", "highlight", "normalize", "reduce_noise", "match_look", "beat_sync")
TRANSITION_NAMES = dict(zip(reels_prefs.TRANSITIONS,
                            ("Automática", "Seca", "Suave", "Escurecer", "Clarear", "Deslizar", "Zoom")))
LIGHT = (("auto", "Automático"), ("ligado", "Ligado"), ("desligado", "Desligado"))
SECTIONS = (("video", "Vídeo e som"), ("caption", "Legendas"), ("places", "Onde salvar"), ("keys", "Teclas"), ("machine", "Computador"), ("help", "Ajuda"))
FRAMINGS = (("auto", "Automático", "Segue o formato da referência."),
            ("cover", "Preencher a tela", "A imagem ocupa tudo. As bordas podem ser cortadas."),
            ("fit", "Mostrar a cena inteira", "Põe um fundo desfocado em volta."),
            ("subject", "Centralizar a pessoa", "Acompanha o rosto principal."))


def _target(root: Path) -> Path:
    return theme.preference_path(root).with_name(FILE)


def load(studio, allowed: dict) -> None:
    """Aplica o que foi guardado; valor estranho é ignorado."""
    try:
        saved = json.loads(_target(studio.root).read_text(encoding="utf-8"))
        if not isinstance(saved, dict):
            return
    except (OSError, ValueError):
        return
    for name in SWITCHES:
        if type(saved.get(name)) is bool:
            getattr(studio, name).set(saved[name])
    for name, values in allowed.items():
        if isinstance(saved.get(name), str) and saved[name] in values:
            getattr(studio, name).set(saved[name])
    studio.caption_options = CaptionOptions.from_record(saved.get("caption_options"))


def save(studio, allowed: dict) -> None:
    record = {name: bool(getattr(studio, name).get()) for name in SWITCHES}
    record.update({name: getattr(studio, name).get() for name in allowed})
    options = studio.caption_options
    record["caption_options"] = {name: getattr(options, name) for name in ("font", "color", "size", "position")}
    reels_prefs.write_all(studio.root, {**reels_prefs.read_all(studio.root), **record})  # guarda as outras chaves


class SettingsPage:
    def __init__(self, studio, page: tk.Frame, qualities: dict, levels: dict):
        self.studio = studio
        self.allowed = {"export_quality": qualities, "music_level": levels,
                        "framing": {value: title for value, title, _detail in FRAMINGS}}
        self.controls: list = []
        px = studio.px
        # o que o app traz de fábrica, antes de aplicar o que foi guardado
        self.factory = {name: getattr(studio, name).get() for name in (*SWITCHES, *self.allowed)}
        load(studio, self.allowed)
        self.appearance = tk.StringVar(master=studio.window, value=theme.MODE)

        top = tk.Frame(page, bg=theme.BG)
        top.pack(fill="x", padx=px(16), pady=(px(14), px(10)))
        studio.label(top, "Configurações", size=16, bg=theme.BG, bold=True).pack(side="left")
        studio.label(top, "Valem para os próximos vídeos e ficam guardadas.", color=theme.MUTED, bg=theme.BG).pack(
            side="left", padx=(px(12), 0), pady=(px(6), 0))
        bar = tk.Frame(page, bg=theme.BG)
        bar.pack(fill="x", padx=px(16), pady=(0, px(10)))
        self.section = tk.StringVar(master=studio.window, value="video")
        self.section_buttons = []
        for key, title in SECTIONS:
            button = ttk.Radiobutton(bar, text=title, value=key, variable=self.section, style="Segment.TRadiobutton",
                                     command=self.show_section)
            button.pack(side="left", padx=(0, px(6)))
            self.section_buttons.append(button)
        self.scroll = theme.ScrollPage(page)
        self.scroll.pack(fill="both", expand=True)
        self.pages, grids = {}, {}
        for key, _title in SECTIONS:
            body = self.pages[key] = tk.Frame(self.scroll.inner, bg=theme.BG)
            columns = grids[key] = []
            for column in range(2):
                body.grid_columnconfigure(column, weight=1, uniform="settings")
                frame = tk.Frame(body, bg=theme.BG)
                frame.grid(row=0, column=column, sticky="new", padx=(0 if column == 0 else px(12), 0))
                columns.append(frame)
        left, right = grids["video"]

        card = self.card(left, "Vídeo", first=True)
        studio.label(card, "Enquadramento", bold=True).pack(anchor="w", pady=(0, px(4)))
        for value, title, detail in FRAMINGS:
            row = tk.Frame(card, bg=theme.CARD)
            row.pack(fill="x")
            self.control(ttk.Radiobutton(row, text=title, value=value, variable=studio.framing,
                                         command=self.changed)).pack(side="left")
            studio.flow(row, detail).pack(side="left", fill="x", expand=True, padx=(px(8), 0))
        self.line(card)
        self.switch(card, "Copiar cor e volume da referência", studio.match_look, "Vale quando a referência é um vídeo.")

        card = self.card(left, "Vídeos novos começam com")
        self.transition_default = self.choice(card, "Transição", "Como um arquivo passa para o outro.",
                                              TRANSITION_NAMES.values(), self.transition_changed)

        card = self.card(left, "Som")
        self.switch(card, "Equilibrar o volume da fala", studio.normalize, "Deixa a voz no mesmo volume o vídeo todo.")
        self.switch(card, "Reduzir ruído de fundo", studio.reduce_noise, "Diminui chiado e barulho do ambiente.")
        self.switch(card, "Cortar na batida", studio.beat_sync, "Sem fala: troca de cena no ritmo da música.")
        self.line(card)
        self.segment(card, "Volume da música", "Baixa sozinha quando alguém fala.",
                     [(key, level[0]) for key, level in levels.items()], studio.music_level)

        card = self.card(grids["caption"][0], "Legendas", first=True)
        self.switch(card, "Copiar a legenda da referência", studio.match_caption_style, "Mesma letra, tamanho e lugar.")
        self.switch(card, "Conferir a legenda antes de criar", studio.review_captions, "Mostra o texto para você corrigir.")
        self.switch(card, "Destacar a palavra falada", studio.highlight, "A palavra muda de cor na hora da fala.")
        self.line(card)
        fields = tk.Frame(card, bg=theme.CARD)
        fields.pack(fill="x")
        self.fields = {}
        for index, (key, title, options) in enumerate((("font", "Letra", FONT_CHOICES), ("color", "Cor", COLOR_CHOICES),
                                                       ("size", "Tamanho", SIZE_CHOICES),
                                                       ("position", "Posição", POSITION_CHOICES))):
            fields.grid_columnconfigure(index % 2, weight=1, uniform="field")
            cell = tk.Frame(fields, bg=theme.CARD)
            cell.grid(row=index // 2, column=index % 2, sticky="ew", padx=(0 if index % 2 == 0 else px(12), 0),
                      pady=(0, px(8)))
            studio.label(cell, title, color=theme.MUTED).pack(anchor="w", pady=(0, px(2)))
            chosen = tk.StringVar(master=studio.window)
            box = self.control(ttk.Combobox(cell, state="readonly", textvariable=chosen, values=tuple(options.values()),
                                            width=12, font=theme.BODY), "readonly")
            box.pack(fill="x")
            box.bind("<<ComboboxSelected>>", lambda _event: self.captions_changed())
            box.bind("<MouseWheel>", lambda _event: "break")  # rolar a página não troca a opção
            self.fields[key] = (chosen, options)

        card = self.card(right, "Sua logo", first=True)
        row = self.row(card, "Imagem no canto do vídeo", "Entra sozinha nos próximos vídeos criados.")
        self.logo_remove = self.control(studio.button(row, "Tirar", self.logo_clear, style="Compact.TButton"))
        self.logo_remove.pack(side="right")
        self.control(studio.button(row, "Escolher", self.logo_choose, style="Compact.TButton")).pack(
            side="right", padx=(0, px(6)))
        row = tk.Frame(card, bg=theme.CARD)
        row.pack(fill="x")
        self.logo_text = tk.StringVar(master=studio.window)
        studio.label(row, variable=self.logo_text, color=theme.MUTED).pack(side="left")
        self.logo_corner = tk.StringVar(master=studio.window)
        box = self.control(ttk.Combobox(row, state="readonly", textvariable=self.logo_corner, width=19, font=theme.BODY,
                                        values=tuple(reels_overlay.CORNERS.values())), "readonly")
        box.pack(side="right")
        box.bind("<<ComboboxSelected>>", lambda _event: self.logo_moved())
        box.bind("<MouseWheel>", lambda _event: "break")

        card = self.card(right, "Minha marca")
        row = self.row(card, "Logo, cores, letra e @", "Para pôr com um clique nas fotos e nos modelos.")
        self.control(studio.button(row, "Criar ou mudar", self.brand_open, style="Compact.TButton")).pack(side="right")
        self.brand_text = tk.StringVar(master=studio.window)
        studio.flow(card, variable=self.brand_text).pack(fill="x")

        card = self.card(right, "Quando o vídeo ficar pronto")
        self.sound = tk.BooleanVar(master=studio.window)
        self.open_ready = tk.BooleanVar(master=studio.window)
        self.switch(card, "Avisar com som", self.sound, "Toca o aviso do Windows.",
                    lambda: self.put("aviso_som", self.sound.get()))
        self.switch(card, "Abrir o vídeo", self.open_ready, "Mostra o vídeo assim que terminar.",
                    lambda: self.put("abrir_pronto", self.open_ready.get()))
        self.line(card)
        row = self.row(card, "Guardar também uma cópia em outra pasta", "O vídeo continua em Meus Reels.")
        self.copy_remove = self.control(studio.button(row, "Tirar", self.copy_clear, style="Compact.TButton"))
        self.copy_remove.pack(side="right")
        self.control(studio.button(row, "Escolher", self.copy_choose, style="Compact.TButton")).pack(
            side="right", padx=(0, px(6)))
        self.copy_text = tk.StringVar(master=studio.window)
        studio.flow(card, variable=self.copy_text).pack(fill="x")

        self.place_texts, self.place_backs = {}, {}
        for side, kind, title, detail in ((grids["places"][0], "videos", "Vídeos", "Reels prontos, vídeos cortados e pedaços separados."),
                                          (grids["places"][1], "fotos", "Fotos", "Fotos editadas, modelos e fotos tiradas de um vídeo.")):
            card = self.card(side, title, first=True)
            studio.flow(card, detail).pack(fill="x", pady=(0, px(8)))
            text = self.place_texts[kind] = tk.StringVar(master=studio.window)
            studio.flow(card, variable=text, color=theme.TEXT).pack(fill="x", pady=(0, px(10)))
            row = tk.Frame(card, bg=theme.CARD)
            row.pack(fill="x")
            self.control(studio.button(row, "Trocar pasta", lambda name=kind: self.place_choose(name), style="Compact.TButton")).pack(side="left")
            studio.button(row, "Abrir", lambda name=kind: self.place_open(name), style="Compact.TButton").pack(side="left", padx=px(6))
            self.place_backs[kind] = self.control(studio.button(row, "Voltar à pasta do app", lambda name=kind: self.place_set(name, ""),
                                                                style="Compact.TButton"))
        self.place_note = tk.StringVar(master=studio.window)
        studio.flow(grids["places"][0], variable=self.place_note, bg=theme.BG).pack(fill="x", pady=(px(10), 0))

        self.key_note = tk.StringVar(master=studio.window, value="Clique na tecla e aperte a nova. Vale qualquer uma, até os botões do mouse.")
        self.key_cards = [self.card(grids["keys"][0], "Cortar vídeo", first=True), self.card(grids["keys"][1], "Editar foto", first=True)]
        self.key_boxes = [tk.Frame(card, bg=theme.CARD) for card in self.key_cards]
        for box in self.key_boxes:
            box.pack(fill="x")
        studio.flow(grids["keys"][1], variable=self.key_note, bg=theme.BG).pack(fill="x", pady=(px(12), px(8)))
        studio.button(grids["keys"][1], "Voltar às teclas originais", self.keys_back, style="Bg.TButton").pack(anchor="w")
        self.keys_show()

        left, right = grids["machine"]
        card = self.card(left, "Computador fraco", first=True)
        self.light = tk.StringVar(master=studio.window)
        studio.label(card, "Usar menos o computador", bold=True).pack(anchor="w")
        studio.flow(card, "Ligado: o PC fica livre para outras coisas, mas o vídeo demora mais. "
                    "A qualidade é a mesma. Automático liga sozinho em PC fraco.").pack(fill="x", pady=(px(2), px(8)))
        row = tk.Frame(card, bg=theme.CARD)
        row.pack(fill="x")
        for value, title in LIGHT:
            self.control(ttk.Radiobutton(row, text=title, value=value, variable=self.light, style="Segment.TRadiobutton",
                                         command=lambda: self.put("modo_leve", self.light.get()))).pack(
                side="left", padx=(0, px(6)))

        card = self.card(right, "Espaço no disco", first=True)
        self.sizes = {}
        for key, title, folders in (("Prontos", "Vídeos prontos", ("Prontos",)),
                                    ("Referencias", "Referências", ("Referencias",)),
                                    ("Brutos", "Edições guardadas", ("Projetos", "Brutos")),
                                    ("Temp", "Temporários", ("Temp",))):
            row = tk.Frame(card, bg=theme.CARD)
            row.pack(fill="x", pady=(0, px(6)))
            studio.button(row, "Abrir", lambda name=key: self.open_folder(name), style="Compact.TButton").pack(
                side="right")
            size = tk.StringVar(master=studio.window, value="…")
            studio.label(row, variable=size, color=theme.MUTED).pack(side="right", padx=(0, px(10)))
            studio.label(row, title).pack(side="left")
            self.sizes[key] = size, folders
        self.line(card)
        row = self.row(card, "Sobras de edições", "Apaga só restos antigos. Vídeos e fotos ficam.")
        self.clean_button = self.control(studio.button(row, "Limpar temporários", self.clean, style="Compact.TButton"))
        self.clean_button.pack(side="right")
        self.clean_text = tk.StringVar(master=studio.window)
        studio.flow(card, variable=self.clean_text).pack(fill="x")

        left, right = grids["help"]
        card = self.card(left, "Tudo funcionando?", first=True)
        row = self.row(card, "Conferir o app", "Não usa internet nem baixa nada.")
        self.check_button = studio.button(row, "Conferir", self.check, style="Compact.TButton")
        self.check_button.pack(side="right")
        self.check_text = tk.StringVar(master=studio.window)
        studio.flow(card, variable=self.check_text, color=theme.TEXT).pack(fill="x")

        card = self.card(right, "Aparência e ajuda", first=True)
        self.segment(card, "Tema", "O ícone do app muda junto.", (("escuro", "Escuro"), ("claro", "Claro")),
                     self.appearance, self.theme_changed)
        self.accent = tk.StringVar(master=studio.window, value="vermelho")
        self.segment(card, "Cor dos botões", "Vale aqui e no Foco.", theme.ACCENTS.items(), self.accent, self.accent_changed)
        self.letters = tk.StringVar(master=studio.window)
        self.segment(card, "Tamanho das letras", "Vale quando abrir o app de novo.",
                     (("normal", "Normal"), ("grande", "Grande")), self.letters,
                     lambda: self.put("letras", self.letters.get()))
        self.line(card)
        row = self.row(card, "Detalhes da edição", "Registro técnico do último vídeo, para achar um erro.")
        studio.button(row, "Abrir", studio.details, style="Compact.TButton").pack(side="right")
        self.line(card)
        row = self.row(card, f"Versão {reels_versao.VERSION}", "O app avisa sozinho quando sair outra.")
        studio.button(row, "Procurar", self.search_update, style="Compact.TButton").pack(side="right")
        self.line(card)
        row = self.row(card, "Voltar tudo ao padrão", "A logo e os vídeos ficam.")
        self.control(studio.button(row, "Voltar", self.factory_reset, style="Compact.TButton")).pack(side="right")
        self.show_section()
        self.refresh()

    def card(self, parent, title: str, first: bool = False) -> tk.Frame:
        card = theme.Card(parent, padx=18, pady=14)
        card.pack(fill="x", pady=(0 if first else self.studio.px(12), 0))
        self.studio.label(card.body, title, size=12, bold=True).pack(anchor="w", pady=(0, self.studio.px(8)))
        return card.body

    def line(self, card) -> None:
        tk.Frame(card, bg=theme.BORDER, height=1).pack(fill="x", pady=self.studio.px(10))

    def row(self, card, title: str, detail: str) -> tk.Frame:
        """Devolve o lado direito da linha; o texto quebra no espaço que sobra."""
        row = tk.Frame(card, bg=theme.CARD)
        row.pack(fill="x", pady=(0, self.studio.px(8)))
        side = tk.Frame(row, bg=theme.CARD)
        side.pack(side="right", padx=(self.studio.px(12), 0))
        words = tk.Frame(row, bg=theme.CARD)
        words.pack(side="left", fill="x", expand=True)
        self.studio.label(words, title).pack(anchor="w")
        self.studio.flow(words, detail).pack(fill="x")
        return side

    def control(self, widget, state: str = "!disabled"):
        self.controls.append((widget, state))
        return widget

    def switch(self, card, title: str, variable, detail: str, command=None) -> None:
        self.control(ttk.Checkbutton(self.row(card, title, detail), variable=variable,
                                     command=command or self.changed)).pack(side="right")

    def choice(self, card, title: str, detail: str, values, command) -> tk.StringVar:
        chosen = tk.StringVar(master=self.studio.window)
        box = self.control(ttk.Combobox(self.row(card, title, detail), state="readonly", textvariable=chosen,
                                        values=tuple(values), width=19, font=theme.BODY), "readonly")
        box.pack(side="right")
        box.bind("<<ComboboxSelected>>", lambda _event: command())
        box.bind("<MouseWheel>", lambda _event: "break")
        return chosen

    def segment(self, card, title: str, detail: str, options, variable, command=None) -> list:
        side, buttons = self.row(card, title, detail), []
        for value, text in options:
            button = ttk.Radiobutton(side, text=text, value=value, variable=variable, style="Segment.TRadiobutton",
                                     command=command or self.changed)
            button.pack(side="left", padx=(self.studio.px(4), 0))
            if command is None:
                self.control(button)
            buttons.append(button)
        return buttons

    def changed(self) -> None:
        save(self.studio, self.allowed)

    def captions_changed(self) -> None:
        self.studio.caption_options = CaptionOptions.from_record(
            {key: next(code for code, label in options.items() if label == chosen.get())
             for key, (chosen, options) in self.fields.items()})
        self.changed()

    def search_update(self) -> None:
        if self.studio.updates is not None:
            self.studio.updates.info = None  # mostra o cartão de novo, se ele foi fechado
            self.studio.updates.search(lambda text: messagebox.showinfo("Atualização", text, parent=self.studio.window))

    def accent_changed(self) -> None:
        self.put("destaque", self.accent.get())
        theme.set_accent(self.studio.window, self.accent.get())

    def theme_changed(self) -> None:
        if self.appearance.get() != theme.MODE:
            self.studio.toggle_theme()

    def logo_choose(self) -> None:
        name = filedialog.askopenfilename(parent=self.studio.window, title="Escolha a sua logo",
                                          filetypes=[("Imagens", "*.png *.jpg *.jpeg *.webp")])
        if not name:
            return
        try:
            reels_logo.choose(self.studio.root, Path(name))
        except (OSError, ValueError, SyntaxError):
            messagebox.showinfo("Sua logo", "Não consegui abrir essa imagem.", parent=self.studio.window)
        self.logo_show()

    def logo_clear(self) -> None:
        reels_logo.remove(self.studio.root)
        self.logo_show()

    def logo_moved(self) -> None:
        corner = next(key for key, title in reels_overlay.CORNERS.items() if title == self.logo_corner.get())
        try:
            reels_logo.place(self.studio.root, corner)
        except OSError:
            pass

    def brand_open(self) -> None:
        import reels_brand_window
        reels_brand_window.show(self, self.studio.window, self.studio.root, lambda _brand: self.brand_show())

    def brand_show(self) -> None:
        import reels_brand
        brand = reels_brand.load(self.studio.root)
        self.brand_text.set("Nenhuma marca ainda." if brand is None else f"Marca guardada: {brand.handle}" if brand.handle else "Marca guardada.")

    def logo_show(self) -> None:
        logo = reels_logo.saved(self.studio.root)
        self.logo_text.set("Logo guardada." if logo else "Nenhuma logo.")
        self.logo_corner.set(reels_overlay.CORNERS[logo[1] if logo else "direita"])

    def show_section(self) -> None:
        for body in self.pages.values():
            body.pack_forget()
        self.pages[self.section.get()].pack(fill="x", padx=self.studio.px(16), pady=(0, self.studio.px(16)))
        self.scroll.canvas.yview_moveto(0)
        if self.section.get() == "machine":
            self.measure()

    def put(self, name: str, value) -> None:
        if not reels_prefs.put(self.studio.root, name, value):
            messagebox.showinfo("Configurações", "Não consegui guardar essa opção.", parent=self.studio.window)

    def transition_changed(self) -> None:
        name = self.transition_default.get()
        self.put("transicao", next(key for key, title in TRANSITION_NAMES.items() if title == name))
        self.studio.transition.set(name)

    def copy_choose(self) -> None:
        name = filedialog.askdirectory(parent=self.studio.window, title="Onde guardar a cópia dos vídeos prontos",
                                       mustexist=True)
        if not name:
            return
        if Path(name).resolve() == reels_places.videos(self.studio.root).resolve():
            messagebox.showinfo("Cópia dos vídeos", "Essa é a própria pasta de Meus Reels. Escolha outra.",
                                parent=self.studio.window)
            return
        self.put("copia_pasta", str(Path(name)))
        self.load_prefs()

    def keys_show(self) -> None:
        now, studio = reels_keys.chosen(self.studio.root), self.studio
        for page, box in zip(("corte", "foto"), self.key_boxes):
            for child in box.winfo_children():
                child.destroy()
            for action, (text, _key, _more) in reels_keys.TABLE[page].items():
                row = tk.Frame(box, bg=theme.CARD)
                row.pack(fill="x", pady=studio.px(2))
                reels_keys.KeyButton(row, now[page][action], lambda key, page=page, action=action: self.key_put(page, action, key),
                                     self.key_note.set).pack(side="right")
                studio.label(row, text).pack(side="left")

    def key_put(self, page: str, action: str, key: str) -> str:
        problem = reels_keys.put(self.studio.root, page, action, key)
        if not problem:
            self.keys_apply()
        return problem

    def keys_apply(self) -> None:
        for page in (self.studio.cutter, self.studio.photo_page):
            if page is not None:
                page.keys.refresh()

    def keys_back(self) -> None:
        if reels_keys.reset(self.studio.root):
            self.keys_apply()
            self.keys_show()
            self.key_note.set("Pronto: as teclas originais voltaram.")

    def place_choose(self, kind: str) -> None:
        name = filedialog.askdirectory(parent=self.studio.window, mustexist=True, initialdir=str(self.place_of(kind)),
                                       title="Onde salvar os vídeos" if kind == "videos" else "Onde salvar as fotos")
        if not name:
            return
        try:  # confere agora, e não depois de editar
            with tempfile.TemporaryFile(dir=name):
                pass
        except OSError:
            messagebox.showinfo("Onde salvar", "Não consigo salvar nessa pasta. Escolha outra.", parent=self.studio.window)
            return
        self.place_set(kind, str(Path(name)))

    def place_of(self, kind: str) -> Path:
        folder = (reels_places.videos if kind == "videos" else reels_places.photos)(self.studio.root)
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def place_open(self, kind: str) -> None:
        self.studio.open(self.place_of(kind))

    def place_set(self, kind: str, folder: str) -> None:
        if not reels_places.choose(self.studio.root, kind, folder):
            messagebox.showinfo("Onde salvar", "Não consegui guardar essa opção.", parent=self.studio.window)
        self.place_show()

    def place_show(self) -> None:
        root = self.studio.root
        chosen = reels_places.chosen(root)
        for kind, text in self.place_texts.items():
            missing = chosen[kind] and not Path(chosen[kind]).is_dir()
            text.set(f"Não achei {chosen[kind]}. Enquanto isso, salvo na pasta do app." if missing else
                     str((reels_places.videos if kind == "videos" else reels_places.photos)(root)))
            self.place_backs[kind].pack_forget()
            if chosen[kind]:
                self.place_backs[kind].pack(side="left")
        self.place_note.set("Você escolheu a mesma pasta para os dois: separei em Vídeos e Fotos dentro dela." if reels_places.same(*chosen.values()) and
                            Path(chosen["videos"]).is_dir() else
                            "Vale para o que você salvar daqui para a frente. O que já existe fica onde está.")

    def copy_clear(self) -> None:
        self.put("copia_pasta", "")
        self.load_prefs()

    def load_prefs(self) -> None:
        root = self.studio.root
        self.transition_default.set(TRANSITION_NAMES[reels_prefs.get(root, "transicao")])
        for variable, name in ((self.sound, "aviso_som"), (self.open_ready, "abrir_pronto"), (self.light, "modo_leve"),
                               (self.letters, "letras")):
            variable.set(reels_prefs.get(root, name))
        self.place_show()
        self.keys_show()
        self.keys_apply()
        self.accent.set(reels_prefs.get(root, "destaque"))
        folder = reels_prefs.get(root, "copia_pasta")
        if not folder:
            self.copy_text.set("Nenhuma pasta escolhida.")
        else:
            self.copy_text.set(folder if Path(folder).is_dir() else f"Pasta não encontrada: {folder}")

    def open_folder(self, name: str) -> None:
        if name == "Prontos":
            self.place_open("videos")
            return
        folder = self.studio.root / name
        folder.mkdir(exist_ok=True)
        self.studio.open(folder)

    def background(self, work, done) -> None:
        """Conta demorada fora da janela; a resposta chega quando ficar pronta."""
        box: list = []
        Thread(target=lambda: box.append(work()), daemon=True).start()

        def wait() -> None:
            if box:
                done(box[0])
            else:
                self.studio.window.after(150, wait)

        wait()

    def measure(self) -> None:
        root = self.studio.root
        for size, folders in self.sizes.values():
            self.background(lambda paths=folders: sum(path.stat().st_size for path in reels_places.ready(root)) if paths == ("Prontos",)
                            else reels_prefs.size_of(*(root / name for name in paths)),
                            lambda total, variable=size: variable.set(reels_prefs.readable(total)))

    def clean(self) -> None:
        if self.studio.busy:
            self.clean_text.set("Espere o vídeo terminar.")
            return
        self.clean_text.set("Limpando…")

        def done(result) -> None:
            removed, kept = result
            self.clean_text.set((f"{removed} sobra(s) apagada(s)." if removed else "Nada para limpar.") +
                                (f" {kept} em uso ou recente(s) ficaram." if kept else ""))
            self.measure()

        self.background(lambda: reels_prefs.clean_temporary(self.studio.root), done)

    def check(self) -> None:
        self.check_text.set("Conferindo…")
        self.check_button.state(["disabled"])

        def done(found) -> None:
            self.check_button.state(["!disabled"])
            wrong = sum(not ok for ok, _text in found)
            title = "Está tudo certo." if not wrong else f"{wrong} coisa(s) para resolver:"
            self.check_text.set("\n".join([title, *(("✓ " if ok else "✗ ") + text
                                                    for ok, text in sorted(found, key=lambda item: item[0]))]))

        self.background(lambda: reels_prefs.check_up(self.studio.root), done)

    def factory_reset(self) -> None:
        if not messagebox.askyesno("Voltar ao padrão", "Voltar todas as configurações ao padrão?\n\n"
                                   "A sua logo, os seus vídeos e as suas fotos ficam.", default="no", parent=self.studio.window):
            return
        for name, value in self.factory.items():
            getattr(self.studio, name).set(value)
        self.studio.caption_options = CaptionOptions()
        reels_places.choose(self.studio.root, "videos", "")  # lembra a pasta antiga, para os vídeos não sumirem da lista
        reels_prefs.write_all(self.studio.root, {reels_places.OLD: reels_prefs.get(self.studio.root, reels_places.OLD)})
        self.studio.save_small, self.studio.save_quality = False, "alta"
        self.studio.post_choice.set("Instagram: Reels")
        self.studio.choose_post()
        self.studio.transition.set("Automática")
        self.changed()
        self.refresh()
        theme.set_accent(self.studio.window, "vermelho")
        if theme.MODE != theme.DEFAULT_MODE:
            self.studio.toggle_theme()

    def refresh(self) -> None:
        """Um projeto retomado traz as opções dele; as caixas acompanham."""
        for key, (chosen, options) in self.fields.items():
            chosen.set(options[getattr(self.studio.caption_options, key)])
        self.appearance.set(theme.MODE)
        self.logo_show()
        self.brand_show()
        self.load_prefs()
        if self.section.get() == "machine":
            self.measure()

    def lock(self, busy: bool) -> None:
        for widget, state in self.controls:
            if busy:
                widget.state(["disabled"])
            elif state == "readonly":
                widget.state(["!disabled", "readonly"])
            else:
                widget.state(["!disabled"])
