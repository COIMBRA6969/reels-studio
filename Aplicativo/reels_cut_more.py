"""Mais coisas do "Cortar vídeo": continuar depois, legenda da fala, figurinhas e juntar vídeos.

``More`` é parte de ``CutPage``, como ``Tools``.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from pathlib import Path
import shutil
import tempfile
from threading import Event
import tkinter as tk
from tkinter import colorchooser, filedialog, messagebox, ttk

import reels_cut
import reels_cut_draft as draft
import reels_cut_extra as extra
import reels_cut_join as join
import reels_cut_layers as layers
import reels_cut_speech as speech
import reels_cut_time as timing
from reels_emoji_window import EmojiWindow
from reels_cut_tools import COLORS, LOOKS, Tools, clock
import reels_photo_edit
import reels_stickers as stickers
import reels_sheet
import reels_theme as theme
import reels_tiles

PICTURES = [("Imagens", ("*.png", "*.jpg", "*.jpeg", "*.webp", "*.bmp", "*.gif")), ("Todos os arquivos", "*.*")]
JOIN_TYPES = [("Vídeos", ("*.mp4", "*.mov", "*.mkv", "*.webm")), ("Todos os arquivos", "*.*")]
STICKER_NAMES = {kind: name for name, kind in stickers.KINDS.items()} | {"emoji": "Emoji", "imagem": "Imagem"}


def short(text: str, size: int = 22) -> str:
    return text if len(text) <= size else text[:size - 1] + "…"


class More:
    # -- montagem ------------------------------------------------------------
    def start_more(self) -> None:
        """Antes de montar a tela."""
        self.originals: list[Path] = []
        self.listening = (False, [])  # (só o que falta, trechos que estão sendo ouvidos)
        self.paths: list[Path] = []
        self.sources: list = []
        self.restore: dict | None = None
        self.stickers: list = []
        self.chosen_sticker = 0
        self.phrases: list = []
        self.caption_style = layers.Style()
        self.cancel: Event | None = None
        self.caption_window = None
        self.draft_path: Path | None = None
        self.draft_timer = None
        self.kept_state = None  # o que já está no rascunho (ou no vídeo salvo)
        self.dragging_thing: str | None = None

    def dot_row(self, parent, action):
        px = self.studio.px
        row = self.keep(tk.Frame(parent, bg=theme.BG))
        for index, color in enumerate(COLORS):
            dot = tk.Frame(row, bg=color, width=px(22), height=px(22), cursor="hand2", highlightthickness=1,
                           highlightbackground=theme.EDGE)
            dot.grid(row=0, column=index, padx=(0, px(4)))
            dot.bind("<Button-1>", lambda _event, color=color: action(color))
        return row

    def pair(self, parent, names, actions, **pack):
        row = self.keep(tk.Frame(parent, bg=theme.BG), **pack)
        made = reels_tiles.tools(row, zip(names, actions))
        self.controls.extend(made)
        return row

    # -- legenda -------------------------------------------------------------
    def draw_caption_section(self, tab) -> None:
        px = self.studio.px
        self.listen_video_button = self.press(tab, "Escrever o que eu falo", self.write_captions)
        self.press(tab, "Escrever a legenda à mão", self.type_caption)
        self.press(tab, "Cobrir palavrões…", self.open_censor)
        box = self.caption_box = tk.Frame(tab, bg=theme.BG)
        self.caption_count = tk.StringVar(master=tab)
        self.keep(self.studio.flow(box, variable=self.caption_count, bg=theme.BG), pady=(px(4), 0))
        self.press(box, "Corrigir as frases…", self.edit_captions, pady=(px(4), 0))
        self.pair(box, ("Aparência", "Apagar"), (self.toggle_caption_style, self.drop_captions), pady=(px(4), 0))
        panel = self.caption_panel = tk.Frame(box, bg=theme.BG)
        self.caption_size = tk.DoubleVar(master=panel, value=7)
        self.heading(panel, "Tamanho")
        self.scale(panel, self.caption_size, 3, 20, self.set_caption_style)
        self.heading(panel, "Estilo")
        self.caption_look = tk.StringVar(master=panel, value="contorno")
        self.choices(panel, self.caption_look, [(name, key) for key, name in LOOKS.items()], self.set_caption_style)
        self.heading(panel, "Letra")
        self.caption_font = tk.StringVar(master=panel, value="Arial")
        font = self.keep(ttk.Combobox(panel, textvariable=self.caption_font, values=list(reels_photo_edit.FONTS),
                                      state="readonly"))
        font.bind("<<ComboboxSelected>>", lambda _event: (font.selection_clear(), self.set_caption_style()))
        self.press(panel, "Mais letras…", lambda: self.pick_font("legenda"), style="Bg.Ghost.TButton", pady=(px(4), 0))
        self.heading(panel, "Cor")
        self.dot_row(panel, lambda color: self.set_caption_style(color=color))

    def toggle_caption_style(self) -> None:
        if self.caption_panel.winfo_manager():
            self.caption_panel.pack_forget()
        else:
            self.caption_panel.pack(fill="x")

    def set_caption_style(self, **changes) -> None:
        if not self.ready():
            return
        self.caption_style = replace(self.caption_style, size=int(round(self.caption_size.get())),
                                     look=self.caption_look.get(), font=self.caption_font.get(), **changes)
        self.change()

    def show_captions(self) -> None:
        count = len(self.phrases)
        self.listen_video_button.configure(text="Escrever o que eu falo" if not count else
                                           "Escrever o que falta" if self.unheard() else "Escrever de novo")
        self.caption_count.set(f"{count} frase{'s' if count != 1 else ''}. Arraste a legenda no vídeo "
                               "para mudar de lugar.")
        if count:
            self.caption_box.pack(fill="x", after=self.listen_video_button.master)
        else:
            self.caption_box.pack_forget()
            self.caption_panel.pack_forget()

    def write_captions(self) -> None:
        if not self.ready():
            return
        missing = self.unheard()
        if self.phrases and not missing and not messagebox.askyesno(
                "Legenda", "Escrever de novo troca as frases e apaga as correções. Continuar?", parent=self.window):
            return
        self.player._pause()
        cancel = self.cancel = Event()
        root, source, pieces, more = self.studio.root, self.source, missing or self.kept(), self.look.more
        self.listening = bool(missing), list(pieces)

        def work(report, progress):
            try:
                return speech.phrases(root, source, pieces, more, lambda done: progress(done, 1), cancel)
            except speech.Cancelled:
                return None

        self.start("captions", "Ouvindo o vídeo para escrever a legenda… Pode levar alguns minutos.", work)

    def cancel_captions(self) -> None:
        self.stop_reading()
        if self.cancel is not None:
            self.cancel.set()
            self.status.set("Parando…")

    def got_captions(self, found) -> None:
        self.status_label.configure(fg=theme.TEXT)
        if found is None:
            self.status.set("Parei. Nada mudou.")
            return
        if not found:
            self.status.set("Não ouvi nenhuma fala nesse vídeo.")
            return
        added, ranges = self.listening
        # Frases de partes cortadas que já foram ouvidas continuam guardadas, para o caso de voltarem.
        old = [p for p in self.phrases
               if added or not any(a <= (p.start + p.end) / 2 < b for a, b in ranges)]
        self.phrases = sorted([*old, *found], key=lambda p: p.start)
        self.heard = tuple(timing.merged([*self.heard, *ranges]))
        self.job = None
        self.show_captions()
        self.change()
        self.status.set("Legenda pronta. Clique em Corrigir as frases para conferir o que foi escrito.")

    def unheard(self) -> list:
        """Pedaços que vão ficar e ainda não têm legenda escrita."""
        return timing.missing(self.heard, self.kept()) if self.phrases else []

    def warn_captions(self) -> None:
        if not self.phrases:
            return
        self.show_captions()
        if self.unheard():
            self.status.set("Esse pedaço ainda não tem legenda. Em Legendas, clique em “Escrever o que falta”.")

    def drop_captions(self) -> None:
        if self.ready() and messagebox.askyesno("Legenda", "Apagar a legenda inteira?", parent=self.window):
            self.phrases, self.heard = [], ()
            self.close_captions()
            self.show_captions()
            self.change()

    def close_captions(self) -> None:
        if self.caption_window is not None:
            if self.caption_window.winfo_exists():
                self.caption_window.destroy()
            self.caption_window = None

    def type_caption(self) -> None:
        """Uma frase nova no ponto em que o vídeo está, para quem não quer a IA."""
        if not self.ready():
            return
        self.player._pause()
        start = min(self.player.position, max(0.0, self.duration - .5))
        if any(phrase.start <= start < phrase.end for phrase in self.phrases):
            self.status.set("Aqui já tem uma frase. Pare o vídeo em outro ponto, ou clique em Corrigir.")
            return
        end = min([start + 2.5, self.duration, *(phrase.start for phrase in self.phrases if phrase.start > start)])
        self.remember()
        if not self.phrases:
            self.heard = tuple(self.kept())
        self.phrases = sorted([*self.phrases, layers.Phrase(start, end, "Escreva aqui")], key=lambda phrase: phrase.start)
        self.show_captions()
        self.change()
        self.edit_captions(next(index for index, phrase in enumerate(self.phrases) if phrase.start == start))

    def edit_captions(self, first: int = 0) -> None:
        if not self.ready() or not self.phrases:
            return
        self.close_captions()
        self.player._pause()
        px = self.studio.px
        window = self.caption_window = reels_sheet.Sheet(self.window, side=True)
        theme.window(window, "Frases da legenda")
        window.bind("<Escape>", lambda _event: window.destroy())
        foot = tk.Frame(window, bg=theme.BG)
        foot.pack(side="bottom", fill="x", padx=px(14), pady=(px(8), px(14)))
        words = tk.StringVar(master=window)
        entry = ttk.Entry(window, textvariable=words, font=theme.BODY)
        entry.pack(side="bottom", fill="x", padx=px(14), pady=(px(8), 0))
        self.studio.label(window, "Clique numa frase e corrija o texto embaixo.", color=theme.MUTED,
                          bg=theme.BG).pack(anchor="w", padx=px(14), pady=(px(12), px(4)))
        holder = tk.Frame(window, bg=theme.BG)
        holder.pack(fill="both", expand=True, padx=px(14))
        tree = ttk.Treeview(holder, show="tree", selectmode="browse", style="Parts.Treeview", height=8)
        bar = ttk.Scrollbar(holder, command=tree.yview)
        bar.pack(side="right", fill="y")
        tree.pack(side="left", fill="both", expand=True)
        tree.configure(yscrollcommand=bar.set)

        def line(phrase) -> str:
            return f"  {clock(phrase.start)}   {phrase.text}"

        def fill(select: int = 0) -> None:
            tree.delete(*tree.get_children())
            for index, phrase in enumerate(self.phrases):
                tree.insert("", "end", iid=str(index), text=line(phrase))
            if self.phrases:
                select = min(select, len(self.phrases) - 1)
                tree.selection_set(str(select))
                tree.see(str(select))

        def chosen() -> int | None:
            found = tree.selection()
            return int(found[0]) if found and int(found[0]) < len(self.phrases) else None

        def picked(_event=None) -> None:
            index = chosen()
            if index is None or not self.ready() or self.player.media is None:
                return
            words.set(self.phrases[index].text)
            self.player._pause()
            self.player._seek(self.phrases[index].start + .05)

        def typed(_event=None) -> None:
            index = chosen()
            if index is None or not self.ready() or words.get() == self.phrases[index].text:
                return
            self.phrases[index] = replace(self.phrases[index], text=words.get()[:200], words=())
            tree.item(str(index), text=line(self.phrases[index]))
            self.change()

        def erase() -> None:
            index = chosen()
            if index is None or not self.ready():
                return
            del self.phrases[index]
            words.set("")
            fill(index)
            self.show_captions()
            self.change()
            if not self.phrases:
                window.destroy()

        tree.bind("<<TreeviewSelect>>", picked)
        entry.bind("<KeyRelease>", typed)
        self.studio.button(foot, "Apagar esta frase", erase, style="Bg.TButton").pack(side="left")
        self.studio.button(foot, "Pronto", window.destroy, style="Bg.Primary.TButton").pack(side="right")
        fill(first)
        theme.fit(window, 520, 480, parent=self.studio.window)
        picked()
        entry.focus_set()
        entry.select_range(0, "end")

    def shown_caption(self) -> str:
        """A frase que a prévia mostra agora."""
        if not self.phrases or not self.pieces:
            return ""
        if self.talk:
            number = round(self.talk["moment"] * self.rate())
            return next((text for a, b, text in reels_cut.events_of(self.sources, self.kept(), self.look)
                         if a <= number < b), "")
        position = self.player.position
        return next((p.text for p in self.phrases if p.start <= position < p.end), "")

    # -- figurinhas ----------------------------------------------------------
    def draw_sticker_tab(self, tab) -> None:
        px = self.studio.px
        self.heading(tab, "Colar no vídeo")
        grid = self.keep(tk.Frame(tab, bg=theme.BG))
        self.add_sticker_buttons = reels_tiles.tools(grid, (
            ("Emoji…", self.pick_emoji), ("Imagem ou logo…", self.pick_picture), ("Minha marca", self.add_brand),
            ("Esconder rosto, placa ou nome", lambda: self.add_sticker("esconder"))))
        self.heading(tab, "Formas")
        grid = self.keep(tk.Frame(tab, bg=theme.BG))
        self.shape_pictures = []
        for index, (name, kind) in enumerate((name, kind) for name, kind in stickers.KINDS.items() if kind != "esconder"):
            picture = theme.photo(self.window, stickers.drawn(kind, "", "#ff3b3b", 0, px(28)))
            self.shape_pictures.append(picture)
            made = ttk.Button(grid, image=picture, command=lambda kind=kind: self.add_sticker(kind), style="Bg.Tool.TButton", cursor="hand2")
            made.grid(row=index // 5, column=index % 5, sticky="nsew", padx=1, pady=1)
            theme.tooltip(made, name)
            grid.grid_columnconfigure(index % 5, weight=1, uniform="sticker")
            self.add_sticker_buttons.append(made)
        self.controls.extend(self.add_sticker_buttons)
        self.sticker_var = tk.IntVar(master=tab, value=0)
        self.sticker_list = self.keep(tk.Frame(tab, bg=theme.BG), pady=(px(6), 0))
        panel = self.sticker_panel = tk.Frame(tab, bg=theme.BG)
        self.sticker_size, self.sticker_turn = tk.DoubleVar(master=panel), tk.DoubleVar(master=panel)
        self.sticker_start, self.sticker_end = tk.DoubleVar(master=panel), tk.DoubleVar(master=panel)
        self.sticker_start_text, self.sticker_end_text = tk.StringVar(master=panel), tk.StringVar(master=panel)
        self.heading(panel, "Tamanho")
        self.scale(panel, self.sticker_size, 5, 100, self.set_sticker_style)
        self.turn_box = tk.Frame(panel, bg=theme.BG)
        self.turn_box.pack(fill="x")
        self.heading(self.turn_box, "Girar")
        self.scale(self.turn_box, self.sticker_turn, -180, 180, self.set_sticker_style)
        self.color_box = tk.Frame(panel, bg=theme.BG)
        self.color_box.pack(fill="x")
        self.heading(self.color_box, "Cor")
        self.dot_row(self.color_box, lambda color: self.set_sticker(color=color))
        self.press(self.color_box, "Outra cor…", self.pick_sticker_color, style="Bg.Ghost.TButton", pady=(px(4), 0))
        self.heading(panel, variable=self.sticker_start_text)
        self.sticker_start_scale = self.scale(panel, self.sticker_start, 0, 1, lambda: self.set_sticker_time("start"))
        self.heading(panel, variable=self.sticker_end_text)
        self.sticker_end_scale = self.scale(panel, self.sticker_end, 0, 1, lambda: self.set_sticker_time("end"))
        self.pair(panel, ("Começar aqui", "Sumir aqui"),
                  (lambda: self.sticker_here("start"), lambda: self.sticker_here("end")), pady=(px(4), 0))
        self.draw_motion_box(panel, "figura")
        self.press(panel, "Apagar esta figurinha", self.drop_sticker, pady=(px(6), 0))
        self.hint(tab, "Arraste a figurinha em cima do vídeo para mudar de lugar.")
        self.draw_inset_section(tab)

    def pick_emoji(self) -> None:
        if self.ready():
            self.player._pause()
            EmojiWindow(self.studio.window, self.studio.root, lambda emoji: self.add_sticker("emoji", emoji))

    def pick_picture(self) -> None:
        name = filedialog.askopenfilename(parent=self.window, title="Escolha a imagem ou o logo", filetypes=PICTURES)
        if name:
            self.add_picture(name)

    def add_picture(self, name) -> None:
        if not stickers.picture_ok(str(name)):
            self.fail("Não consegui abrir essa imagem.")
            return
        self.add_sticker("imagem", str(name))

    def add_brand(self) -> None:
        """O logo e o @ guardados em "Minha marca", no vídeo inteiro."""
        if not self.ready():
            return
        import reels_brand

        try:
            made = reels_brand.stickers(self.studio.root, reels_brand.load(self.studio.root), self.out_size(),
                                        end=round(self.final_seconds(), 1))
        except (OSError, ValueError):
            self.fail("Não consegui colocar a sua marca. Confira o logo em Minha marca.")
            return
        made = [item for item in made if item not in self.stickers]
        if not made:
            self.status.set("Monte a sua marca primeiro, em Minha marca (logo ou @).")
            return
        if len(self.stickers) + len(made) > stickers.MAX_STICKERS:
            self.status.set(f"Cabem {stickers.MAX_STICKERS} figurinhas. Apague uma antes.")
            return
        self.stickers.extend(made)
        self.chosen_sticker = len(self.stickers) - 1
        self.draw_stickers()
        self.change()

    def add_sticker(self, kind: str, content: str = "") -> None:
        if not self.ready():
            return
        if len(self.stickers) >= stickers.MAX_STICKERS:
            self.status.set(f"Cabem {stickers.MAX_STICKERS} figurinhas. Apague uma antes.")
            return
        total = round(self.final_seconds(), 1)
        start = round(self.final_time(self.player.position), 1)
        if start > total - 1:
            start = max(0.0, total - 4)
        end = min(total, start + 4)
        x, y, size = .5, .45, 25
        if kind == "esconder":
            start, end, size = 0.0, total, 30
        elif kind == "imagem":
            start, end, x, y, size = 0.0, total, .8, .12, 22
        self.stickers.append(stickers.Sticker(kind=kind, x=x, y=y, size=size, content=content, start=start,
                                              end=max(end, start + .3),
                                              color="#ff3b3b" if kind != "balao" else "#ffffff"))
        self.chosen_sticker = len(self.stickers) - 1
        self.draw_stickers()
        self.change()

    def draw_stickers(self) -> None:
        for child in self.sticker_list.winfo_children():
            if child in self.controls:
                self.controls.remove(child)
            child.destroy()
        for index, item in enumerate(self.stickers):
            name = STICKER_NAMES.get(item.kind, "Figurinha")
            if item.kind == "emoji":
                name += f" {item.content}"
            radio = ttk.Radiobutton(self.sticker_list, value=index, variable=self.sticker_var,
                                    command=self.choose_sticker, style="Bg.Segment.TRadiobutton",
                                    text=f"{index + 1}. {name}")
            radio.pack(fill="x", pady=(0, self.studio.px(3)))
            self.controls.append(radio)
        self.sticker_var.set(self.chosen_sticker)
        if self.stickers:
            self.sticker_panel.pack(fill="x", after=self.sticker_list)
        else:
            self.sticker_panel.pack_forget()
        self.load_sticker()

    def choose_sticker(self) -> None:
        self.chosen_sticker = self.sticker_var.get()
        self.load_sticker()
        if self.ready() and self.player.media is not None:
            item = self.stickers[self.chosen_sticker]
            if not stickers.visible(item, self.final_time(self.player.position)):
                self.player._pause()
                self.seek_final(item.start + .05)

    def load_sticker(self) -> None:
        if not self.stickers:
            return
        item = self.stickers[self.chosen_sticker]
        self.loading = True
        self.sticker_size.set(item.size)
        self.sticker_turn.set(item.turn)
        for box, wanted in ((self.turn_box, item.kind != "esconder"),
                            (self.color_box, item.kind not in ("esconder", "emoji", "imagem"))):
            box.pack_forget()
        anchor = self.sticker_panel.pack_slaves()[1]
        after = anchor
        for box, wanted in ((self.turn_box, item.kind != "esconder"),
                            (self.color_box, item.kind not in ("esconder", "emoji", "imagem"))):
            if wanted:
                box.pack(fill="x", after=after)
                after = box
        self.loading = False
        self.sticker_times()

    def sticker_times(self) -> None:
        if not self.stickers:
            return
        item = self.stickers[self.chosen_sticker]
        total = max(.1, self.final_seconds())
        loading, self.loading = self.loading, True
        for scale in (self.sticker_start_scale, self.sticker_end_scale):
            scale.configure(to=total)
        self.sticker_start.set(item.start)
        self.sticker_end.set(item.end)
        self.sticker_start_text.set(f"Aparece em {clock(item.start)}")
        self.sticker_end_text.set(f"Some em {clock(item.end)}")
        self.loading = loading

    def set_sticker(self, **changes) -> None:
        if self.loading or not self.ready() or not self.stickers:
            return
        self.stickers[self.chosen_sticker] = replace(self.stickers[self.chosen_sticker], **changes)
        self.sticker_times()
        self.change()

    def set_sticker_style(self) -> None:
        self.set_sticker(size=int(round(self.sticker_size.get())), turn=int(round(self.sticker_turn.get() / 5)) * 5)

    def set_sticker_time(self, side: str) -> None:
        if self.loading or not self.stickers:
            return
        item, total = self.stickers[self.chosen_sticker], self.final_seconds()
        value = round((self.sticker_start if side == "start" else self.sticker_end).get(), 1)
        if side == "start":
            start = min(value, max(0.0, total - .3))
            self.set_sticker(start=start, end=max(item.end, start + .3))
        else:
            end = max(.3, value)
            self.set_sticker(end=end, start=min(item.start, end - .3))
        self.seek_final(value if side == "start" else value - .05)

    def sticker_here(self, side: str) -> None:
        if self.ready() and self.stickers:
            self.player._pause()
            (self.sticker_start if side == "start" else self.sticker_end).set(
                round(self.final_time(self.player.position), 1))
            self.set_sticker_time(side)

    def pick_sticker_color(self) -> None:
        color = colorchooser.askcolor(parent=self.window, title="Cor da figurinha")[1]
        if color:
            self.set_sticker(color=color)

    def drop_sticker(self) -> None:
        if self.ready() and self.stickers:
            del self.stickers[self.chosen_sticker]
            self.chosen_sticker = max(0, min(self.chosen_sticker, len(self.stickers) - 1))
            self.draw_stickers()
            self.change()

    def shown_stickers(self, moment: float) -> list:
        """As do momento e a que está sendo arrumada."""
        editing = self.chosen_sticker if self.tab.get() == "figuras" and not self.talk else -1
        return [replace(item, start=0.0, end=1e9) for index, item in enumerate(self.stickers)
                if stickers.visible(item, moment) or index == editing]

    def drag_text(self, event, press: bool) -> None:
        """Arrastar em cima do vídeo: figurinha, legenda ou texto; no vazio, a vista ou o enquadramento."""
        if not self.ready():
            return
        if self.choosing_area:
            self.pull_area(event, press)
            return
        width, height = self.player.shown_size or (1, 1)
        u, v = self.seen_point(event.x, event.y)
        x, y = min(.98, max(.02, u)), min(.98, max(.02, v))
        if press:
            self.handle = None
            if self.comparing and not self.picking:  # com a comparação aberta, arrastar move a linha
                self.dragging_thing = "antes"
                self.move_divide(event.x)
                return
            if self.picking:
                self.dragging_thing = None
                raw = self.player.media
                self.take_key(round(u * raw.width), round(v * raw.height))
                return
            if self.take_handle(event.x, event.y):
                self.dragging_thing = "handle"
                return
            moment = self.final_time(self.player.position)
            editing = self.chosen_sticker if self.tab.get() == "figuras" else -1
            shown = [replace(item, start=0.0, end=1e9) if stickers.visible(item, moment) or index == editing
                     else replace(item, start=0.0, end=0.0) for index, item in enumerate(self.stickers)]
            found = stickers.touched([self.where_is(item) for item in shown], (u * width, v * height), (width, height), 1.0)
            small = None if found is not None else self.inset_at(u, v, (width, height))
            if small is not None:
                self.chosen_inset, self.front, self.dragging_thing = small, "tela", "inset"
                item = self.insets[small]
                self.drag_from = item.x - u, item.y - v
                self.tab.set("figuras")
                self.show_tab()
                self.draw_insets()
            elif found is not None:
                self.front = "figura"
                self.dragging_thing, self.chosen_sticker = "sticker", found
                self.tab.set("figuras")
                self.show_tab()
                self.draw_stickers()
            elif self.shown_caption() and abs(y - self.caption_style.y) < .09:
                self.dragging_thing = "caption"
            elif Tools.drag_text(self, x, y, True):
                self.dragging_thing = "text"
                return
            elif self.view_zoom > 1:
                self.dragging_thing, self.drag_start, self.drag_from = "view", (event.x, event.y), self.view_box()[:2]
                return
            elif self.look.ratio != "original":
                self.player._pause()
                self.dragging_thing, self.drag_start, self.drag_from = "frame", (event.x, event.y), self.frame_pan
                return
            else:
                self.dragging_thing = None
        thing = self.dragging_thing
        if thing == "antes":
            if self.comparing:
                self.move_divide(event.x)
        elif thing == "handle":
            self.pull_handle(event.x, event.y)
        elif thing == "inset":
            self.set_inset(x=round(min(1.0, max(0.0, u + self.drag_from[0])), 3),
                           y=round(min(1.0, max(0.0, v + self.drag_from[1])), 3))
        elif thing == "sticker":
            self.set_sticker(x=round(x, 3), y=round(y, 3))
        elif thing == "caption":
            self.caption_style = replace(self.caption_style, x=round(x, 3), y=round(y, 3))
            self.change()
        elif thing == "text":
            Tools.drag_text(self, x, y, False)
        elif thing in ("view", "frame"):
            dx = (event.x - self.drag_start[0]) / width / self.view_zoom
            dy = (event.y - self.drag_start[1]) / height / self.view_zoom
            if thing == "view":
                half = .5 / self.view_zoom
                self.view_at = self.drag_from[0] - dx + half, self.drag_from[1] - dy + half
                self.player.redraw()
            elif dx or dy:
                if self.frame_pan == self.drag_from:
                    self.keep_framing()
                self.pan_frame(dx, dy)

    # -- juntar vídeos    # -- juntar vídeos -------------------------------------------------------
    def draw_join_tab(self, tab) -> None:
        px = self.studio.px
        self.join_button = self.press(tab, "Juntar outro vídeo", self.pick_more, pady=(px(8), 0))
        self.video_list = self.keep(tk.Frame(tab, bg=theme.BG), pady=(px(6), 0))
        self.fit_box = tk.Frame(tab, bg=theme.BG)
        self.heading(self.fit_box, "Vídeo de outro tamanho")
        self.join_fit_var = tk.StringVar(master=tab, value="blur")
        self.choices(self.fit_box, self.join_fit_var, [("Fundo borrado", "blur"), ("Cortar as bordas", "cover")],
                     self.change, 1)
        heading = tk.Frame(tab, bg=theme.BG)
        self.after_videos = self.keep(heading)
        self.heading(heading, "Passagem entre cortes e vídeos")
        self.transition_var = tk.StringVar(master=tab, value="seca")
        self.choices(tab, self.transition_var, [(name, key) for key, name in join.TRANSITIONS.items()], self.change, 2)
        self.hint(tab, "A passagem aparece no vídeo salvo. Ela não muda o tamanho do vídeo.")

    def draw_videos(self) -> None:
        for child in self.video_list.winfo_children():
            for widget in child.winfo_children():
                if widget in self.controls:
                    self.controls.remove(widget)
            child.destroy()
        px = self.studio.px
        many = len(self.paths) > 1
        for index, path in enumerate(self.originals if many else []):
            row = tk.Frame(self.video_list, bg=theme.BG)
            row.pack(fill="x", pady=(0, px(3)))
            for name, action, on in (("✕", lambda i=index: self.remove_video(i), True),
                                     ("↓", lambda i=index: self.move_video(i, 1), index + 1 < len(self.originals)),
                                     ("↑", lambda i=index: self.move_video(i, -1), index > 0)):
                made = self.studio.button(row, name, action, style="Bg.Ghost.TButton")
                made.configure(width=2)
                made.pack(side="right")
                if on:
                    self.controls.append(made)
                else:
                    made.state(["disabled"])
            tk.Label(row, text=f"{index + 1}. {short(path.name, 16)}", bg=theme.BG, fg=theme.TEXT,
                     font=theme.BODY, anchor="w").pack(side="left", fill="x", expand=True)
        sizes = {source.size for source in self.sources}
        if len(sizes) > 1:
            self.fit_box.pack(fill="x", before=self.after_videos, padx=(0, px(4)))
        else:
            self.fit_box.pack_forget()

    def pick_more(self) -> None:
        if not self.ready():
            return
        names = filedialog.askopenfilenames(parent=self.window, title="Escolha os vídeos para juntar",
                                            filetypes=JOIN_TYPES)
        if names:
            self.join_videos([Path(name) for name in self.window.tk.splitlist(names)])

    def join_videos(self, added) -> None:
        if not self.ready() or not added:
            return
        if len(self.paths) + len(added) > join.MAX_VIDEOS:
            self.status.set(f"Dá para juntar até {join.MAX_VIDEOS} vídeos.")
            return
        self.player._pause()
        root, have = self.studio.root, list(self.paths)

        def work(report, progress):
            copies = []
            try:
                for number, path in enumerate(added):
                    report(f"Abrindo {path.name}…")
                    copies.append(reels_cut.open_copy(root, path))
                    progress(number + 1, len(added))
                return added, copies, reels_cut.sources_of(root, have[0], [*have[1:], *copies])
            except BaseException:
                for copy in copies:
                    reels_cut.discard_copy(root, copy)
                raise

        self.start("join", "Abrindo o vídeo…", work)

    def joined(self, added, copies, sources) -> None:
        self.remember()
        pieces = [list(piece) for piece in self.pieces]
        pieces += [[source.offset, source.offset + source.seconds, True] for source in sources[len(self.paths):]]
        self.originals += list(added)
        self.paths += list(copies)
        self.reload(pieces, self.phrases, sources, "Vídeo juntado. Na barra, o número mostra onde cada um começa.")

    def rearrange(self, order, message: str) -> None:
        """Nova ordem (ou um a menos): os cortes e a legenda de cada vídeo vão junto com ele."""
        old = self.sources
        self.remember()

        def mine(index, moment):
            return old[index].offset - 1e-4 <= moment < old[index].offset + old[index].seconds - 1e-4

        paths = [self.paths[i] for i in order]
        sources = reels_cut.sources_of(self.studio.root, paths[0], paths[1:])
        pieces, phrases, speeds, holds, heard, points = [], [], [], [], [], []
        for new, index in enumerate(order):
            shift = sources[new].offset - old[index].offset
            pieces += [[a + shift, b + shift, keep] for a, b, keep in self.pieces if mine(index, a)]
            phrases += [replace(p, start=p.start + shift, end=p.end + shift,
                                words=tuple((a + shift, b + shift, w) for a, b, w in p.words))
                        for p in self.phrases if mine(index, p.start)]
            speeds += [(a + shift, b + shift, f) for a, b, f in self.speeds if mine(index, a)]
            holds += [(t + shift, s) for t, s in self.holds if mine(index, t)]
            heard += [(a + shift, b + shift) for a, b in self.heard if mine(index, a)]
            points += [t + shift for t in self.zoom_points if mine(index, t)]
        self.originals = [self.originals[i] for i in order]
        self.paths = paths
        self.speeds, self.holds = tuple(sorted(speeds)), tuple(sorted(holds))
        self.heard, self.zoom_points = tuple(timing.merged(heard)), tuple(sorted(points))
        if len(self.zoom_centers) == len(old):
            self.zoom_centers = tuple(self.zoom_centers[i] for i in order)
        self.look = replace(self.look, speeds=self.speeds, holds=self.holds, heard=self.heard,
                            zoom_points=self.zoom_points if self.zoom else (),
                            zoom_centers=self.zoom_centers if self.zoom else ())
        self.reload(pieces, phrases, sources, message)

    def move_video(self, index: int, delta: int) -> None:
        if self.ready() and 0 <= index + delta < len(self.paths):
            order = list(range(len(self.paths)))
            order[index], order[index + delta] = order[index + delta], order[index]
            self.rearrange(order, "Ordem trocada.")

    def remove_video(self, index: int) -> None:
        if not self.ready() or len(self.paths) < 2:
            return
        others = [i for i in range(len(self.paths)) if i != index]
        if not any(keep and not (self.sources[index].offset - 1e-4 <= a < self.sources[index].offset
                                 + self.sources[index].seconds - 1e-4) for a, _b, keep in self.pieces):
            self.status.set("Sem esse vídeo não sobra nada. Traga um pedaço de volta antes.")
            return
        self.rearrange(others, "Tirei o vídeo da lista. O arquivo continua no computador; Desfazer traz de volta.")

    def reload(self, pieces, phrases, sources, message: str) -> None:
        """A lista de vídeos mudou: abre a prévia de novo com os mesmos ajustes."""
        state = {"pieces": pieces, "look": replace(self.look, more=tuple(str(p) for p in self.paths[1:]),
                                                   captions=tuple(phrases)), "tab": "juntar"}
        self.sources, self.restore, self.resume_warning = sources, state, message
        self.player.close()
        self.player = None
        self.source = self.paths[0]
        self.chosen, self.warnings, self.saved = 0, [], None
        self.show(self.source)

    # -- voltar os ajustes para a tela ----------------------------------------
    def apply_look(self, look: reels_cut.Look) -> None:
        self.turns, self.area = look.turns, tuple(look.area)
        self.speed_var.set(str(look.speed))
        self.ratio_var.set(look.ratio)
        if look.ratio in self.post_box.cget("values"):
            self.post_var.set(look.ratio)
        self.apply_framing(look)
        self.flip_var.set(look.flip)
        self.fade_var.set(look.fade)
        self.clean_var.set(look.clean)
        self.filter_var.set(look.filter)
        self.load_tone(look.tone)
        self.volume_var.set(look.volume)
        self.apply_extras(look)
        self.texts, self.chosen_text = list(look.texts), 0
        self.stickers, self.chosen_sticker = list(look.stickers), 0
        self.phrases = list(look.captions)
        style = self.caption_style = look.caption_style
        self.caption_size.set(style.size)
        self.caption_look.set(style.look)
        self.caption_font.set(style.font)
        self.join_fit_var.set(look.join_fit)
        self.transition_var.set(look.transition)
        self.music, self.voice = look.music, look.voice
        if look.music:
            self.music_volume.set(look.music.volume)
            self.duck_var.set(look.music.duck)
            self.soft_var.set(look.music.fade)
            self.music_name.set(short(look.music.path.name, 30))
            self.music_text.set(f"Volume da música: {look.music.volume}%")
        if look.voice:
            self.voice_volume.set(look.voice.volume)
            self.voice_text.set(f"Volume da voz: {look.voice.volume}%")

    def apply_state(self) -> None:
        """Chamado quando o vídeo terminou de abrir e há algo para repor."""
        state, self.restore = self.restore, None
        total = self.duration
        pieces = [[min(a, total), min(b, total), bool(keep)] for a, b, keep in state["pieces"]]
        pieces = [piece for piece in pieces if piece[1] - piece[0] >= reels_cut.SHORTEST - 1e-6]
        if pieces:
            self.pieces = pieces
        self.apply_look(state["look"])
        self.draw_texts()
        self.draw_stickers()
        self.show_captions()
        self.tab.set(state.get("tab", "cortar"))
        self.show_tab()
        self.look = reels_cut.Look()
        self.change()
        self.dirty = self.changed()

    # -- continuar depois ------------------------------------------------------
    def snapshot(self):
        return tuple(tuple(piece) for piece in self.pieces), self.look, tuple(self.originals)

    def schedule_draft(self) -> None:
        if not self.ready() or self.restore is not None:
            return
        if self.draft_timer is not None:
            self.window.after_cancel(self.draft_timer)
            self.draft_timer = None
        if self.snapshot() != self.kept_state:
            self.draft_timer = self.window.after(800, self.flush_draft)

    def flush_draft(self) -> bool:
        """Grava agora. Falso só quando havia o que guardar e não deu."""
        if self.draft_timer is not None:
            self.window.after_cancel(self.draft_timer)
            self.draft_timer = None
        if self.player is None or not self.pieces or not self.originals or self.restore is not None:
            return True
        state = self.snapshot()
        if state == self.kept_state:
            return True
        try:
            if not self.changed() and len(self.paths) == 1:
                if self.draft_path is not None:  # voltou tudo ao original
                    draft.delete(self.draft_path)
                    self.draft_path = None
                return True
            voice = self.look.voice.path if self.look.voice else None
            made = draft.save(self.studio.root, self.originals,
                              {"pieces": [list(p) for p in self.pieces], "look": draft.pack_look(self.look),
                               "seconds": round(self.final_seconds(), 1)}, voice, self.frame_now())
        except OSError:
            return False
        if self.draft_path not in (None, made):
            draft.delete(self.draft_path)
        self.draft_path, self.kept_state = made, state
        return True

    def finish_draft(self) -> None:
        """O vídeo foi salvo com sucesso: sai do "Continuar" e vai para "Já salvas"."""
        self.flush_draft()
        if self.draft_timer is not None:
            self.window.after_cancel(self.draft_timer)
            self.draft_timer = None
        try:
            draft.finish(self.draft_path or draft.path_for(self.studio.root, self.originals[0]))
        except OSError:  # continua em "Continuar de onde parei"
            pass
        self.kept_state = self.snapshot()

    def draw_drafts(self, parent) -> None:
        px = self.studio.px
        box = self.draft_box = tk.Frame(parent, bg=theme.BG)
        self.studio.label(box, "Continuar de onde parei", size=12, bg=theme.BG, bold=True).pack(anchor="w")
        self.draft_tree = ttk.Treeview(box, show="tree", selectmode="browse", style="Parts.Treeview", height=2)
        self.draft_tree.column("#0", width=px(220), minwidth=px(140), stretch=True)
        self.draft_tree.pack(fill="x", pady=(px(6), 0))
        self.draft_tree.bind("<Double-1>", lambda _event: self.resume_chosen())
        self.draft_tree.bind("<Return>", lambda _event: self.resume_chosen())
        row = tk.Frame(box, bg=theme.BG)
        row.pack(fill="x", pady=(px(4), px(12)))
        self.studio.button(row, "Continuar", self.resume_chosen, style="Bg.TButton").pack(side="left")
        self.studio.button(row, "Apagar", self.delete_chosen, style="Bg.Ghost.TButton").pack(side="right")
        self.draft_items: list = []

    def refresh_drafts(self) -> None:
        self.draft_items = draft.newest(self.studio.root)
        tree = self.draft_tree
        tree.delete(*tree.get_children())
        for index, (_target, data) in enumerate(self.draft_items):
            when = datetime.fromtimestamp(data.get("quando", 0)).strftime("%d/%m %H:%M")
            tree.insert("", "end", iid=str(index), text=f"  {when}  {short(Path(data['videos'][0]['path']).name, 20)}")
        if self.draft_items:
            tree.configure(height=min(3, len(self.draft_items)))
            tree.selection_set("0")
            self.draft_box.pack(side="top", fill="x", before=self.recordings)
        else:
            self.draft_box.pack_forget()

    def chosen_draft(self):
        found = self.draft_tree.selection()
        return self.draft_items[int(found[0])] if found else None

    def resume_chosen(self) -> None:
        found = self.chosen_draft()
        if found and self.job is None:
            self.resume(found[0])

    def delete_chosen(self) -> None:
        found = self.chosen_draft()
        if found and messagebox.askyesno("Continuar depois", "Apagar este trabalho guardado? "
                                         "O vídeo original continua no computador.", parent=self.window):
            draft.delete(found[0])
            self.refresh_drafts()

    def resume(self, target: Path | str) -> None:
        """Abre um trabalho guardado: o arquivo dele ou o código de ``reels_cut_draft.listing``."""
        if isinstance(target, str):
            target = draft.from_code(self.studio.root, target) or Path(target)
        data = draft.load(target)
        if data is None:
            self.fail("Não consegui ler o trabalho guardado.")
            return
        missing, changed = draft.problems(data)
        if missing:
            if messagebox.askyesno("Continuar depois", f"O vídeo “{missing[0]}” não está mais no lugar onde estava.\n\n"
                                   "Se você moveu o arquivo, coloque de volta e tente de novo.\n"
                                   "Quer apagar este trabalho guardado?", parent=self.window):
                draft.delete(target)
                self.refresh_drafts()
            return
        if changed and not messagebox.askyesno(
                "Continuar depois", f"O vídeo “{changed[0]}” mudou depois que você parou. Os cortes podem não bater."
                "\n\nContinuar assim mesmo?", parent=self.window):
            return
        try:
            self.restore_sounds(target, data["look"])
            fields = draft.unpack(data["look"])
            gone = []
            if fields["music"] and not fields["music"].path.is_file():
                fields["music"] = None
                gone.append("a música")
            lost = [s for s in fields["stickers"] if stickers.missing([s])]
            if lost:
                fields["stickers"] = [s for s in fields["stickers"] if s not in lost]
                gone.append("uma imagem colada")
            absent = [item for item in fields["insets"] if not Path(item.path).is_file()]
            if absent:
                fields["insets"] = tuple(item for item in fields["insets"] if item not in absent)
                gone.append("um vídeo da telinha")
            volume = fields.pop("voice", None)
            fields["texts"], fields["stickers"] = tuple(fields["texts"]), tuple(fields["stickers"])
            fields["captions"] = tuple(fields["captions"])
            voice = None
            if volume is not None and draft.voice_of(target).is_file():  # cópia, para o rascunho não se perder
                scratch = Path(self.studio.root) / "Temp"
                scratch.mkdir(exist_ok=True)
                copy = Path(tempfile.mkdtemp(prefix="narracao_", dir=scratch)) / "voz.wav"
                shutil.copyfile(draft.voice_of(target), copy)
                voice = extra.Voice(copy, volume)
            look = reels_cut.Look(voice=voice, **fields)
            pieces = [[float(a), float(b), bool(keep)] for a, b, keep in data["pieces"]]
        except (OSError, ValueError, KeyError, TypeError, reels_cut.CutError):
            self.fail("Não consegui ler o trabalho guardado.")
            return
        self.load_videos([Path(item["path"]) for item in data["videos"]], {"pieces": pieces, "look": look})
        self.draft_path = target
        self.resume_warning = f"Voltou. Mas não achei {' nem '.join(gone)}: escolha de novo." if gone else \
            "Voltou de onde você parou."
