"""Calendário de postagem: a janela do mês, a lista "Para postar" do Início e o aviso com o app aberto.

As contas e o arquivo ficam em reels_calendar. Nada é postado sozinho.
"""
from __future__ import annotations

import calendar
from dataclasses import replace
from datetime import date, datetime, timedelta
import os
from pathlib import Path
import subprocess
import tkinter as tk
from tkinter import font as tkfont, messagebox, ttk

from PIL import Image, ImageDraw, ImageOps

import reels_calendar as engine
import reels_sheet
import reels_theme as theme

VIDEOS = {".mp4", ".mov", ".mkv", ".webm"}
FOLDERS = ("Prontos", "Cortados")
NO_VIDEO = "Nenhum vídeo"
REPEATS = ("Não repetir",) + tuple(f"{n} semanas seguidas" for n in (2, 3, 4, 6, 8, 12))
TASK_FAILED = "Não consegui criar o aviso do Windows. Com o programa aberto eu ainda aviso."
SHORT_DAYS = ("Dom", "Seg", "Ter", "Qua", "Qui", "Sex", "Sáb")


def elide(font, text: str, width: int) -> str:
    text = " ".join(text.split())
    if font.measure(text) <= width:
        return text
    while text and font.measure(text + "…") > width:
        text = text[:-1]
    return text + "…"


def day_title(day: date) -> str:
    week = engine.WEEKDAYS[day.weekday()]
    return f"{week.capitalize()}, {day.day} de {engine.MONTHS[day.month - 1]}"


def videos(root) -> dict[str, Path]:
    """Vídeos de Prontos e de Cortados, o mais novo primeiro: {nome na lista: arquivo}."""
    found = []
    for folder in FOLDERS:
        try:
            for path in (Path(root) / folder).iterdir():
                if path.suffix.casefold() in VIDEOS and path.is_file():
                    found.append((path.stat().st_mtime, f"{path.name}  ({folder})", path))
        except OSError:
            pass
    return {label: path for _, label, path in sorted(found, reverse=True)}


def show_in_folder(path: str, parent) -> None:
    file = Path(path)
    try:
        if file.is_file():
            subprocess.Popen(f'explorer /select,"{file.resolve()}"')
        elif file.parent.is_dir():
            messagebox.showinfo("Abrir pasta", "Esse vídeo não está mais aí. Vou abrir a pasta onde ele estava.",
                                parent=parent)
            os.startfile(str(file.parent))
        else:
            messagebox.showinfo("Abrir pasta", "Não achei esse vídeo. Ele foi movido ou apagado?", parent=parent)
    except OSError:
        messagebox.showinfo("Abrir pasta", "Não consegui abrir a pasta.", parent=parent)


def picture(studio, widget, path: str, size):
    """Miniatura pronta para o Tk. Devolve (imagem, ainda está sendo feita)."""
    file = Path(path)
    found = studio.thumbnails.get(file, studio.tools)
    image = found[0] if found else None
    tile = ImageOps.fit(image, size, Image.LANCZOS).convert("RGBA") if image is not None else \
        Image.new("RGBA", size, theme.RAISED)
    if image is None:
        mark = theme.glyph("video", theme.MUTED, size[0] // 2)
        if mark is not None:
            tile.alpha_composite(mark, ((size[0] - mark.width) // 2, (size[1] - mark.height) // 2))
    tile.putalpha(theme.rounded(*size, theme.px(widget, 5), "#ffffff").getchannel("A"))
    return theme.photo(widget, tile), found is None and studio.thumbnails.key(file) is not None  # vazio nunca fica pronto


def open_calendar(studio, video=None, caption: str = "", day: date | None = None):
    """Uma janela só: se já está aberta, traz para a frente."""
    panel = getattr(studio, "calendar_window", None)
    if panel is None or not panel.alive():
        return CalendarWindow(studio, video, caption, day)
    panel.window.deiconify()
    panel.window.lift()
    panel.window.focus_set()
    if video is not None or caption:
        panel.new_item(video=video, caption=caption)
    elif day is not None and panel.may_leave():
        panel.go_to(day)
    return panel


class CalendarWindow:
    def __init__(self, studio, video=None, caption: str = "", day: date | None = None):
        self.studio = studio
        studio.calendar_window = self
        self.root = studio.root
        self.px = studio.px
        self.items: list[engine.Item] = []
        self.selected = day or date.today()
        self.shown = (self.selected.year, self.selected.month)
        self.editing: engine.Item | None = None  # o que está no formulário
        self.fresh = True
        self.original = None
        self.chips: list = []
        self.cells: list = []
        self.press = None
        self.dragging = False
        self.pictures: list = []  # (rótulo, arquivo, tamanho) esperando a miniatura
        self.timer = None

        window = self.window = reels_sheet.Sheet(studio.window)
        theme.window(window, "Calendário de postagem")
        self.small = tkfont.Font(window, family=theme.FONT, size=8)
        self.small_bold = tkfont.Font(window, family=theme.FONT, size=9, weight="bold")
        self.draw()
        theme.fit(window, 1160, 660, parent=studio.window)
        window.update_idletasks()
        window.minsize(min(self.px(920), window.winfo_width()), min(self.px(540), window.winfo_height()))
        window.protocol("WM_DELETE_WINDOW", self.close)
        window.bind("<Escape>", lambda _event: self.escape())
        window.bind("<Destroy>", self.stopped, add="+")
        self.reload()
        if video is not None or caption:
            self.new_item(video=video, caption=caption)

    # -- montagem ---------------------------------------------------------
    def draw(self) -> None:
        px, studio, window = self.px, self.studio, self.window
        top = tk.Frame(window, bg=theme.BG)
        top.pack(fill="x", padx=px(16), pady=(px(12), px(4)))
        add = studio.button(top, "Novo post", self.new_item, style="Bg.Primary.TButton")
        add.pack(side="right")
        theme.iconed(add, "add", "ON_ACCENT", 13)
        studio.button(top, "‹", lambda: self.turn(-1), style="Bg.TButton").pack(side="left")
        self.month_name = tk.StringVar(master=window)
        title = studio.label(top, variable=self.month_name, size=15, bg=theme.BG, bold=True)
        title.configure(width=16, anchor="center")
        title.pack(side="left", padx=px(4))
        studio.button(top, "›", lambda: self.turn(1), style="Bg.TButton").pack(side="left")
        studio.button(top, "Hoje", lambda: self.may_leave() and self.go_to(date.today()), style="Bg.Ghost.TButton").pack(
            side="left", padx=(px(8), 0))
        self.note = tk.StringVar(master=window)
        self.note_line = studio.flow(window, variable=self.note, bg=theme.BG)
        self.note_line.pack(fill="x", padx=px(16))
        self.say("")

        body = tk.Frame(window, bg=theme.BG)
        body.pack(fill="both", expand=True, padx=px(16), pady=(px(6), px(14)))
        side = self.side = tk.Frame(body, bg=theme.CARD, width=px(370), highlightthickness=1,
                                    highlightbackground=theme.BORDER)
        side.pack(side="right", fill="y", padx=(px(12), 0))
        side.pack_propagate(False)
        self.board = tk.Canvas(body, bg=theme.BG, highlightthickness=0, borderwidth=0, width=1, height=1)
        self.board.pack(side="left", fill="both", expand=True)
        self.board.bind("<Configure>", lambda _event: self.paint())
        self.board.bind("<<ReelsTheme>>", lambda _event: self.paint())
        self.board.bind("<ButtonPress-1>", self.down)
        self.board.bind("<B1-Motion>", self.move)
        self.board.bind("<ButtonRelease-1>", self.up)
        self.board.bind("<Double-Button-1>", self.double)

        # Lista do dia.
        self.day_view = tk.Frame(side, bg=theme.CARD)
        head = tk.Frame(self.day_view, bg=theme.CARD)
        head.pack(fill="x", padx=px(14), pady=(px(12), px(8)))
        self.day_name = tk.StringVar(master=window)
        studio.label(head, variable=self.day_name, size=12, bold=True).pack(anchor="w")
        studio.button(head, "+ Adicionar neste dia", lambda: self.new_item(), style="TButton").pack(
            fill="x", pady=(px(8), 0))
        self.list_scroll = theme.ScrollPage(self.day_view, background=theme.CARD)
        self.list_scroll.pack(fill="both", expand=True, padx=(px(14), px(4)), pady=(0, px(8)))

        # Formulário.
        self.form_view = tk.Frame(side, bg=theme.CARD)
        foot = tk.Frame(self.form_view, bg=theme.CARD)
        foot.pack(side="bottom", fill="x", padx=px(14), pady=(px(6), px(12)))
        studio.button(foot, "Salvar", self.save_form, style="Primary.TButton").pack(side="right")
        studio.button(foot, "Cancelar", lambda: self.may_leave() and self.show_day()).pack(side="left")
        self.form_scroll = theme.ScrollPage(self.form_view, background=theme.CARD)
        self.form_scroll.pack(fill="both", expand=True, padx=(px(14), px(4)), pady=(px(10), 0))
        form = tk.Frame(self.form_scroll.inner, bg=theme.CARD)
        form.pack(fill="x", padx=(0, px(8)))
        self.form_name = tk.StringVar(master=window)
        studio.label(form, variable=self.form_name, size=12, bold=True).pack(anchor="w")

        def caption_of(text, pady=6):
            studio.label(form, text, color=theme.MUTED).pack(anchor="w", pady=(px(pady), px(2)))

        caption_of("Título")
        self.title_var = tk.StringVar(master=window)
        self.title_entry = ttk.Entry(form, textvariable=self.title_var, width=20)
        self.title_entry.pack(fill="x")
        row = tk.Frame(form, bg=theme.CARD)
        row.pack(fill="x", pady=(px(6), 0))
        row.grid_columnconfigure(2, weight=1)
        for column, text in enumerate(("Dia", "Hora", "Rede")):
            studio.label(row, text, color=theme.MUTED).grid(row=0, column=column, sticky="w", padx=(0, px(8)),
                                                            pady=(0, px(2)))
        self.date_var = tk.StringVar(master=window)
        self.time_var = tk.StringVar(master=window)
        self.network_var = tk.StringVar(master=window)
        ttk.Entry(row, textvariable=self.date_var, width=10).grid(row=1, column=0, padx=(0, px(8)))
        ttk.Entry(row, textvariable=self.time_var, width=5).grid(row=1, column=1, padx=(0, px(8)))
        ttk.Combobox(row, textvariable=self.network_var, values=engine.NETWORKS, state="readonly", width=10).grid(
            row=1, column=2, sticky="ew")

        caption_of("Vídeo")
        media = tk.Frame(form, bg=theme.CARD)
        media.pack(fill="x")
        self.thumb = tk.Label(media, bg=theme.CARD, borderwidth=0)
        self.thumb.pack(side="left", anchor="n", padx=(0, px(8)))
        choose = tk.Frame(media, bg=theme.CARD)
        choose.pack(side="left", fill="x", expand=True)
        self.video_var = tk.StringVar(master=window)
        self.video_box = ttk.Combobox(choose, textvariable=self.video_var, state="readonly", width=10)
        self.video_box.pack(fill="x")
        self.video_box.bind("<<ComboboxSelected>>", lambda _event: self.picked())
        self.folder_btn = studio.button(choose, "Abrir pasta",
                                        lambda: show_in_folder(str(self.chosen_video()), window),
                                        style="Compact.TButton")
        self.folder_btn.pack(anchor="w", pady=(px(6), 0))

        legend = tk.Frame(form, bg=theme.CARD)
        legend.pack(fill="x", pady=(px(6), px(2)))
        studio.label(legend, "Legenda", color=theme.MUTED).pack(side="left")
        studio.button(legend, "Copiar", lambda: self.copy(self.text_value()), style="Compact.TButton").pack(side="right")
        self.text = tk.Text(form, height=4, width=20, wrap="word", undo=True)
        theme.text_widget(self.text)
        self.text.configure(padx=px(8), pady=px(6))
        self.text.pack(fill="x")

        self.repeat_row = tk.Frame(form, bg=theme.CARD)
        studio.label(self.repeat_row, "Repetir toda semana", color=theme.MUTED).pack(side="left")
        self.repeat_var = tk.StringVar(master=window)
        ttk.Combobox(self.repeat_row, textvariable=self.repeat_var, values=REPEATS, state="readonly", width=19).pack(
            side="right")
        self.done_var = tk.BooleanVar(master=window)
        self.done_check = ttk.Checkbutton(form, text="Já postei", variable=self.done_var)
        self.remind_var = tk.BooleanVar(master=window)
        self.remind_check = ttk.Checkbutton(form, text="Avisar mesmo com o programa fechado",
                                            variable=self.remind_var)
        self.remind_check.pack(anchor="w", pady=(px(8), 0))
        tip = studio.flow(form, engine.TIP)
        tip.pack(fill="x", pady=(px(8), px(4)))

    def alive(self) -> bool:
        try:
            return bool(self.window.winfo_exists())
        except tk.TclError:
            return False

    def stopped(self, event) -> None:
        if event.widget is self.window and self.timer is not None:
            self.studio.window.after_cancel(self.timer)
            self.timer = None

    def say(self, text: str, error: bool = False) -> None:
        self.note.set(text or "O app não posta sozinho: ele guarda, lembra e deixa tudo à mão.")
        self.note_line.configure(fg=theme.ERROR if error else theme.MUTED)

    # -- dados ------------------------------------------------------------
    def reload(self) -> None:
        try:
            self.items = engine.load(self.root)
        except engine.CalendarError as exc:
            self.items = []
            self.say(str(exc), True)
        self.paint()
        if self.editing is None:
            self.show_day()

    def changed(self) -> None:
        self.reload()
        notify_changed(self.studio)

    def attempt(self, action):
        """Grava; se não der, explica e devolve None."""
        try:
            return action()
        except engine.CalendarError as exc:
            messagebox.showinfo("Calendário", str(exc), parent=self.window)
            self.reload()
            return None

    def sync(self, items) -> None:
        """Cria ou apaga as tarefas do Windows fora da linha da janela."""
        if not items:
            return
        failed: list = []
        thread = engine.sync_tasks(self.root, [item.id for item in items], failed)

        def wait() -> None:
            if thread.is_alive():
                self.studio.window.after(200, wait)
            elif failed and self.alive():
                self.say(TASK_FAILED, True)

        self.studio.window.after(200, wait)

    # -- mês --------------------------------------------------------------
    def turn(self, step: int) -> None:
        year, number = self.shown
        number += step
        year, number = year + (number - 1) // 12, (number - 1) % 12 + 1
        if not 2000 <= year <= 2100:
            return
        self.shown = (year, number)
        today = date.today()
        if self.editing is None:
            self.selected = today if (today.year, today.month) == self.shown else date(year, number, 1)
            self.show_day()
        self.paint()

    def go_to(self, day: date) -> None:
        self.selected, self.shown = day, (day.year, day.month)
        self.paint()
        self.show_day()

    def paint(self) -> None:
        board, px = self.board, self.px
        board.configure(bg=theme.BG)
        board.delete("all")
        self.chips, self.cells = [], []
        year, number = self.shown
        self.month_name.set(f"{engine.MONTHS[number - 1].capitalize()} {year}")
        width, height = board.winfo_width(), board.winfo_height()
        if width < 50 or height < 50:
            return
        head = px(22)
        weeks = calendar.Calendar(6).monthdatescalendar(year, number)
        wide, tall = (width - 1) / 7, (height - head - 1) / len(weeks)
        for column, name in enumerate(SHORT_DAYS):
            board.create_text(column * wide + wide / 2, head / 2, text=name, fill=theme.MUTED, font=self.small_bold)
        by_day: dict = {}
        for item in self.items:
            by_day.setdefault(item.day, []).append(item)
        today, now = date.today(), datetime.now()
        chosen_box = None
        for line, days in enumerate(weeks):
            for column, day in enumerate(days):
                x0, y0 = round(column * wide), round(head + line * tall)
                x1, y1 = round((column + 1) * wide), round(head + (line + 1) * tall)
                inside = day.month == number
                board.create_rectangle(x0, y0, x1, y1, fill=theme.CARD if inside else theme.BG, outline=theme.BORDER)
                self.cells.append(((x0, y0, x1, y1), day))
                if day == self.selected:
                    chosen_box = (x0 + 1, y0 + 1, x1 - 1, y1 - 1)
                mark = px(20)
                if day == today:
                    board.create_oval(x0 + px(3), y0 + px(3), x0 + px(3) + mark, y0 + px(3) + mark,
                                      fill=theme.ACCENT, outline=theme.ACCENT)
                board.create_text(x0 + px(3) + mark / 2, y0 + px(3) + mark / 2, text=str(day.day), font=self.small_bold,
                                  fill=theme.ON_ACCENT if day == today else theme.TEXT if inside else theme.DISABLED)
                items = by_day.get(day, [])
                chip, gap = px(18), px(2)
                top = y0 + px(3) + mark + px(2)
                slots = max(1, int((y1 - top - 1 + gap) // (chip + gap)))
                visible = items if len(items) <= slots else items[:slots - 1]
                for place, item in enumerate(visible):
                    y = top + place * (chip + gap)
                    box = (x0 + px(3), y, x1 - px(3), y + chip)
                    self.draw_chip(item, box, now)
                    self.chips.append((box, item))
                if len(items) > len(visible):
                    y = top + len(visible) * (chip + gap) + chip / 2
                    if not visible:  # célula baixa: o número vai ao lado do dia
                        y = y0 + px(3) + mark / 2
                    board.create_text(x1 - px(6), y, anchor="e", text=f"+{len(items) - len(visible)}",
                                      font=self.small_bold, fill=theme.MUTED)
        if chosen_box:
            board.create_rectangle(*chosen_box, outline=theme.ACCENT_MARK, width=2)

    def draw_chip(self, item, box, now, tag="") -> None:
        board, px = self.board, self.px
        x0, y0, x1, y1 = box
        board.create_rectangle(x0, y0, x1, y1, fill=theme.RAISED, outline="", tags=tag)
        board.create_rectangle(x0, y0, x0 + px(4), y1, fill=engine.COLORS[item.network], outline="", tags=tag)
        late = not item.done and item.when <= now
        words = ("✓ " if item.done else "! " if late else "") + f"{item.time} {item.name}"
        board.create_text(x0 + px(7), (y0 + y1) / 2, anchor="w", font=self.small, tags=tag,
                          text=elide(self.small, words, x1 - x0 - px(10)),
                          fill=theme.MUTED if item.done else theme.ERROR if late else theme.TEXT)

    # -- mouse no mês -----------------------------------------------------
    @staticmethod
    def at(boxes, x, y):
        return next((value for (x0, y0, x1, y1), value in boxes if x0 <= x < x1 and y0 <= y < y1), None)

    def down(self, event) -> None:
        self.board.focus_set()
        item = self.at(self.chips, event.x, event.y)
        self.press = (event.x, event.y, item, self.at(self.cells, event.x, event.y))
        self.dragging = False

    def move(self, event) -> None:
        if self.press is None or self.press[2] is None:
            return
        x, y, item, _day = self.press
        if not self.dragging and abs(event.x - x) + abs(event.y - y) < self.px(7):
            return
        self.dragging = True
        self.board.configure(cursor="fleur")
        self.board.delete("ghost")
        target = next((box for box, _ in self.cells
                       if box[0] <= event.x < box[2] and box[1] <= event.y < box[3]), None)
        if target:
            self.board.create_rectangle(*target, outline=theme.ACCENT_MARK, width=2, dash=(4, 3), tags="ghost")
        half = self.px(60)
        self.draw_chip(item, (event.x - half, event.y - self.px(9), event.x + half, event.y + self.px(9)),
                       datetime.now(), "ghost")

    def up(self, event) -> None:
        press, self.press = self.press, None
        self.board.configure(cursor="")
        self.board.delete("ghost")
        if press is None:
            return
        _x, _y, item, day = press
        if self.dragging:
            self.dragging = False
            target = self.at(self.cells, event.x, event.y)
            if item is not None and target is not None and target != item.day:
                self.move_item(item, target)
        elif day is not None:
            if self.editing is not None:
                if not self.may_leave():
                    return
            self.selected = day
            self.paint()
            self.show_day()

    def double(self, event) -> None:
        item, day = self.at(self.chips, event.x, event.y), self.at(self.cells, event.x, event.y)
        if item is not None:
            self.edit_item(item)
        elif day is not None:
            self.selected = day
            self.paint()
            self.new_item()

    def move_item(self, item, day: date) -> None:
        if self.editing is not None and not self.may_leave():
            return
        new = self.attempt(lambda: engine.change(self.root, item.id, date=day.isoformat()))
        if new is None:
            return
        self.selected, self.editing = day, None
        self.changed()
        self.say(f"“{new.name}” mudou para {day:%d/%m}.")
        if new.remind:
            self.sync([new])

    # -- lista do dia -----------------------------------------------------
    def show_day(self) -> None:
        self.editing = None
        self.form_view.pack_forget()
        self.day_view.pack(fill="both", expand=True)
        self.day_name.set(day_title(self.selected))
        inner, studio, px = self.list_scroll.inner, self.studio, self.px
        for child in inner.winfo_children():
            child.destroy()
        self.pictures = []
        items = [item for item in self.items if item.day == self.selected]
        if not items:
            studio.flow(inner, "Nada marcado neste dia.").pack(fill="x", pady=px(8))
        now = datetime.now()
        for item in items:
            card = tk.Frame(inner, bg=theme.CARD, highlightthickness=1, highlightbackground=theme.BORDER)
            card.pack(fill="x", pady=(0, px(8)), padx=(0, px(8)))
            tk.Frame(card, bg=engine.COLORS[item.network], width=px(5)).pack(side="left", fill="y")
            body = tk.Frame(card, bg=theme.CARD)
            body.pack(side="left", fill="x", expand=True, padx=px(10), pady=px(8))
            status = " · postado ✓" if item.done else " · atrasado" if item.when <= now else ""
            studio.label(body, f"{item.time} · {item.network}{status}",
                         color=theme.ERROR if status == " · atrasado" else theme.MUTED).pack(anchor="w")
            middle = tk.Frame(body, bg=theme.CARD)
            middle.pack(fill="x", pady=(px(2), px(6)))
            if item.file:
                label = tk.Label(middle, bg=theme.CARD, borderwidth=0)
                label.pack(side="left", anchor="n", padx=(0, px(8)))
                self.show_picture(label, item.file, (px(40), px(58)))
            words = tk.Frame(middle, bg=theme.CARD)
            words.pack(side="left", fill="x", expand=True)
            studio.flow(words, item.name, color=theme.TEXT, bold=True).pack(fill="x")
            if item.caption.strip():
                short = " ".join(item.caption.split())
                studio.flow(words, short if len(short) <= 70 else short[:69] + "…").pack(fill="x")
            if item.file and not Path(item.file).is_file():
                studio.flow(words, "Vídeo não encontrado.", color=theme.ERROR).pack(fill="x")
            if item.remind and not item.done and item.when > now:
                studio.flow(words, "Avisa com o programa fechado.").pack(fill="x")
            buttons = tk.Frame(body, bg=theme.CARD)
            buttons.pack(fill="x")
            actions = (("Editar", lambda i=item: self.edit_item(i), True),
                       ("Desmarcar" if item.done else "Já postei", lambda i=item: self.toggle(i), True),
                       ("Copiar legenda", lambda i=item: self.copy(i.caption), bool(item.caption.strip())),
                       ("Abrir pasta", lambda i=item: show_in_folder(i.file, self.window), bool(item.file)),
                       ("Duplicar", lambda i=item: self.duplicate(i), True),
                       ("Apagar", lambda i=item: self.delete(i), True))
            for index, (text, action, allowed) in enumerate(actions):
                buttons.grid_columnconfigure(index % 2, weight=1, uniform="action")
                button = studio.button(buttons, text, action, style="Compact.TButton")
                button.grid(row=index // 2, column=index % 2, sticky="ew", padx=(0 if index % 2 == 0 else px(6), 0),
                            pady=(0 if index < 2 else px(4), 0))
                if not allowed:
                    button.state(["disabled"])
        self.list_scroll.canvas.yview_moveto(0)

    def show_picture(self, label, file: str, size) -> None:
        label.picture, waiting = picture(self.studio, label, file, size)
        label.configure(image=label.picture)
        if waiting:
            self.pictures.append((label, file, size))
            if self.timer is None:
                self.timer = self.studio.window.after(200, self.wait_pictures)

    def wait_pictures(self) -> None:
        self.timer = None
        waiting, self.pictures = self.pictures, []
        for label, file, size in waiting:
            if label.winfo_exists():
                self.show_picture(label, file, size)

    # -- ações ------------------------------------------------------------
    def toggle(self, item) -> None:
        new = self.attempt(lambda: engine.change(self.root, item.id, done=not item.done))
        if new is not None:
            self.changed()
            if new.remind:
                self.sync([new])

    def copy(self, text: str) -> None:
        if not text.strip():
            self.say("Ainda não há legenda para copiar.")
            return
        self.window.clipboard_clear()
        self.window.clipboard_append(text)
        self.say("Legenda copiada. É só colar na rede.")

    def duplicate(self, item) -> None:
        if self.attempt(lambda: engine.duplicate(self.root, item.id)) is not None:
            self.changed()
            self.say("Cópia criada no mesmo dia. Arraste para outro dia ou clique em Editar.")

    def delete(self, item) -> None:
        if not messagebox.askyesno("Apagar do calendário", f"Apagar “{item.name}” do calendário?\n\n"
                                   "O vídeo continua no computador.", default="no", parent=self.window):
            return
        if self.attempt(lambda: engine.remove(self.root, item.id)) is not None:
            self.changed()
            self.say("Apagado do calendário.")
            if item.remind:
                self.sync([item])

    # -- formulário -------------------------------------------------------
    def new_item(self, video=None, caption: str = "") -> None:
        if not self.may_leave():
            return
        now = datetime.now()
        day = self.selected
        if video is not None or caption:  # veio de outra tela: hoje
            day = now.date()
        time = "18:00"
        if day == now.date() and now.hour >= 18:
            if now.hour < 23:
                time = f"{now.hour + 1:02d}:00"
            else:
                day, time = day + timedelta(days=1), "12:00"
        self.selected, self.shown = day, (day.year, day.month)
        self.paint()
        item = engine.Item(date=day.isoformat(), time=time, caption=caption, file=str(video) if video else "",
                           title=Path(video).stem if video else "")
        self.open_form(item, True)

    def edit_item(self, item) -> None:
        if not self.may_leave():
            return
        self.selected = item.day
        self.paint()
        self.open_form(item, False)

    def open_form(self, item, fresh: bool) -> None:
        self.editing, self.fresh = item, fresh
        self.day_view.pack_forget()
        self.form_view.pack(fill="both", expand=True)
        self.form_name.set("Novo post" if fresh else "Editar post")
        self.title_var.set(item.title)
        self.date_var.set(f"{item.day:%d/%m/%Y}")
        self.time_var.set(item.time)
        self.network_var.set(item.network)
        self.choices = videos(self.root)
        chosen = NO_VIDEO
        if item.file:
            same = os.path.normcase(os.path.abspath(item.file))
            chosen = next((label for label, path in self.choices.items()
                           if os.path.normcase(os.path.abspath(path)) == same), None)
            if chosen is None:
                chosen = Path(item.file).name
                self.choices[chosen] = Path(item.file)
        self.video_box.configure(values=(NO_VIDEO, *self.choices))
        self.video_var.set(chosen)
        self.text.delete("1.0", "end")
        self.text.insert("1.0", item.caption)
        self.text.edit_reset()
        self.repeat_var.set(REPEATS[0])
        self.done_var.set(item.done)
        self.remind_var.set(item.remind)
        if fresh:
            self.done_check.pack_forget()
            self.repeat_row.pack(fill="x", pady=(self.px(8), 0), before=self.remind_check)
        else:
            self.repeat_row.pack_forget()
            self.done_check.pack(anchor="w", pady=(self.px(8), 0), before=self.remind_check)
        self.picked()
        self.original = self.form_values()
        self.form_scroll.canvas.yview_moveto(0)
        self.title_entry.focus_set()

    def text_value(self) -> str:
        return self.text.get("1.0", "end-1c")

    def chosen_video(self):
        return self.choices.get(self.video_var.get())

    def picked(self) -> None:
        video = self.chosen_video()
        if video is None:
            self.thumb.pack_forget()
            self.folder_btn.state(["disabled"])
            return
        self.folder_btn.state(["!disabled"])
        if not self.thumb.winfo_manager():
            self.thumb.pack(side="left", anchor="n", padx=(0, self.px(8)), before=self.thumb.master.pack_slaves()[0])
        self.show_picture(self.thumb, str(video), (self.px(44), self.px(64)))
        self.video_box.selection_clear()

    def form_values(self):
        return (self.title_var.get(), self.date_var.get(), self.time_var.get(), self.network_var.get(),
                self.video_var.get(), self.text_value(), self.repeat_var.get(), self.done_var.get(),
                self.remind_var.get())

    def may_leave(self) -> bool:
        """Pergunta antes de jogar fora o que foi escrito no formulário."""
        if self.editing is None or self.form_values() == self.original:
            self.editing = None
            return True
        if messagebox.askyesno("Calendário", "Sair sem salvar o que você escreveu?", default="no", parent=self.window):
            self.editing = None
            return True
        return False

    def save_form(self) -> None:
        old = self.editing
        if old is None:
            return
        try:
            day = engine.parse_date(self.date_var.get())
            time = engine.parse_time(self.time_var.get())
        except ValueError as exc:
            messagebox.showinfo("Calendário", str(exc), parent=self.window)
            return
        video = self.chosen_video()
        item = replace(old, date=day.isoformat(), time=time, network=self.network_var.get(),
                       title=self.title_var.get().strip(), caption=self.text_value().strip(),
                       file=str(video) if video else "", done=self.done_var.get(), remind=self.remind_var.get())
        if self.fresh:
            weeks = self.repeat_var.get()
            made = self.attempt(lambda: engine.add(self.root, item, 1 if weeks == REPEATS[0]
                                                   else int(weeks.split()[0])))
        else:
            changes = {name: getattr(item, name) for name in
                       ("date", "time", "network", "title", "caption", "file", "done", "remind")}
            saved = self.attempt(lambda: engine.change(self.root, old.id, **changes))
            made = None if saved is None else [saved]
        if made is None:
            return
        self.editing = None
        self.selected, self.shown = day, (day.year, day.month)
        self.changed()
        past = item.remind and not item.done and item.when <= datetime.now()
        self.say("Essa hora já passou, então o Windows não vai avisar." if past else
                 f"Guardado em {len(made)} semanas." if len(made) > 1 else "Guardado.", past)
        self.sync([entry for entry in made if entry.remind or old.remind])

    def escape(self) -> None:
        if self.editing is not None:
            if self.may_leave():
                self.show_day()
        else:
            self.close()

    def close(self) -> None:
        if self.may_leave():
            self.window.destroy()


# ---------- Início e aviso com o programa aberto ----------
def notify_changed(studio) -> None:
    posts = getattr(getattr(studio, "home", None), "posts", None)
    if posts is not None:
        posts.refresh()


def dot(widget, network: str, size: int):
    image = Image.new("RGBA", (size * 4, size * 4), (0, 0, 0, 0))
    ImageDraw.Draw(image).ellipse((0, 0, size * 4 - 1, size * 4 - 1), fill=engine.COLORS[network])
    return theme.photo(widget, image.resize((size, size), Image.LANCZOS))


class HomePosts:
    """A faixa "Para postar" do Início, e o relógio que avisa na hora marcada."""
    MOST = 6

    def __init__(self, studio, body: tk.Frame):
        self.studio = studio
        px = studio.px
        self.font = tkfont.Font(studio.window, font=theme.BODY)
        self.rows: list = []
        self.shown = None
        self.columns = 0
        box = tk.Frame(body, bg=theme.BG)
        box.pack(fill="x", pady=(px(22), 0))
        head = tk.Frame(box, bg=theme.BG)
        head.pack(fill="x")
        studio.label(head, "Para postar", size=12, bg=theme.BG, bold=True).pack(side="left")
        self.note = tk.StringVar(master=studio.window)
        studio.button(head, "Calendário", lambda: open_calendar(studio), style="Bg.TButton").pack(side="right")
        studio.label(head, variable=self.note, color=theme.MUTED, bg=theme.BG).pack(side="left", padx=(px(12), 0))
        self.grid = tk.Frame(box, bg=theme.BG)
        self.grid.bind("<Configure>", lambda _event: self.place())
        # Relógio: no máximo uma olhada a cada 30 segundos.
        self.since = datetime.now()
        self.told: set = set()
        self.banner = None
        studio.window.after(30_000, self.tick)

    def refresh(self) -> None:
        try:
            items = engine.load(self.studio.root)
        except engine.CalendarError as exc:
            self.note.set(str(exc))
            return
        now = datetime.now()
        late, today, coming = engine.agenda(items, now)
        entries = [(item, "Atrasado") for item in late[-3:]] + [(item, "Hoje") for item in today] + \
                  [(item, "") for item in coming]
        hidden = len(late) + len(today) + len(coming) - len(entries[:self.MOST])
        entries = entries[:self.MOST]
        self.note.set("Nada marcado." if not entries else f"e mais {hidden} no calendário" if hidden else "")
        key = [(item.id, item.date, item.time, item.network, item.name, when) for item, when in entries]
        if key == self.shown:
            return
        self.shown = key
        for button in self.rows:
            button.destroy()
        self.rows, self.columns = [], 0
        studio = self.studio
        for item, when in entries:
            button = studio.button(self.grid, "", lambda day=item.day: open_calendar(studio, day=day),
                                   style="Saved.TButton")
            button.picture = dot(button, item.network, studio.px(10))
            button.words = (f"{when or f'{item.day:%d/%m}'}"
                            f"{f' {item.day:%d/%m}' if when == 'Atrasado' else ''} · {item.time} · {item.network} · "
                            f"{item.name}")
            button.configure(image=button.picture, compound="left")
            self.rows.append(button)
        if self.rows:
            self.grid.pack(fill="x", pady=(studio.px(8), 0))
            self.place()
        else:
            self.grid.pack_forget()

    def place(self) -> None:
        width = self.grid.winfo_width()
        columns = 2 if width <= 1 or width >= self.studio.px(720) else 1
        room = max(120, (width if width > 1 else self.studio.px(900)) // columns - self.studio.px(52))
        for button in self.rows:
            button.configure(text="  " + elide(self.font, button.words, room))
        if columns == self.columns:
            return
        self.columns = columns
        for column in range(2):
            self.grid.grid_columnconfigure(column, weight=1 if column < columns else 0,
                                           uniform="post" if column < columns else "")
        for index, button in enumerate(self.rows):
            button.grid(row=index // columns, column=index % columns, sticky="ew",
                        padx=(0 if index % columns == 0 else self.studio.px(10), 0), pady=(0, self.studio.px(6)))

    def tick(self) -> None:
        try:
            self.check()
        finally:
            self.studio.window.after(30_000, self.tick)

    def check(self, now: datetime | None = None) -> None:
        """Mostra o aviso do que chegou na hora com o programa aberto."""
        try:
            items = engine.load(self.studio.root)
        except engine.CalendarError:
            return
        now = now or datetime.now()
        new = [item for item in engine.due(items, now)
               if item.when >= self.since and (item.id, item.date, item.time) not in self.told]
        if not new:
            return
        self.told.update((item.id, item.date, item.time) for item in new)
        self.refresh()
        self.show_banner(new)

    def show_banner(self, items) -> None:
        self.hide_banner()
        studio = self.studio
        px = studio.px
        item = items[-1]
        banner = self.banner = tk.Frame(studio.window, bg=theme.CARD, highlightthickness=2,
                                        highlightbackground=theme.ACCENT_MARK)
        inside = tk.Frame(banner, bg=theme.CARD)
        inside.pack(padx=px(14), pady=px(10))
        more = f"  (+{len(items) - 1})" if len(items) > 1 else ""
        studio.label(inside, f"Hora de postar · {item.network}{more}", bold=True).pack(anchor="w")
        studio.label(inside, f"{item.time} · {elide(self.font, item.name, px(260))}", color=theme.MUTED).pack(anchor="w")
        buttons = tk.Frame(inside, bg=theme.CARD)
        buttons.pack(fill="x", pady=(px(8), 0))

        def see() -> None:
            self.hide_banner()
            open_calendar(studio, day=item.day)

        studio.button(buttons, "Ver", see, style="Outline.TButton").pack(side="right", padx=(px(8), 0))
        studio.button(buttons, "Fechar", self.hide_banner, style="Compact.TButton").pack(side="right")
        banner.place(relx=1.0, rely=1.0, x=-px(18), y=-px(18), anchor="se")
        banner.lift()
        studio.window.bell()

    def hide_banner(self) -> None:
        if self.banner is not None:
            self.banner.destroy()
            self.banner = None
