"""Página que abre dentro da janela do Reels Studio, no lugar de uma janela solta.

``Sheet`` responde aos mesmos pedidos de um ``tk.Toplevel`` (título, tamanho, fechar, Esc), então o resto do app não
precisa saber a diferença. ``side=True`` encosta a página na direita e deixa o resto da janela à vista.
"""
from __future__ import annotations

import re
import tkinter as tk
from tkinter import ttk

import reels_theme as theme

FULL = .8  # acima desta parte da janela, a página ocupa tudo
_make, _top = tk.BaseWidget.__init__, tk.Misc.winfo_toplevel


def _made(self, master, *args, **more):
    """Cada peça criada numa página manda os atalhos para a página, e não para a janela principal."""
    _make(self, master, *args, **more)
    sheet = getattr(master, "_sheet", None)
    if sheet is not None and not isinstance(self, tk.Toplevel):
        self._sheet = sheet
        self.bindtags(tuple(str(sheet) if tag == "." else tag for tag in self.bindtags()))


def _toplevel(self):
    return getattr(self, "_sheet", None) or _top(self)


tk.BaseWidget.__init__ = _made
tk.Misc.winfo_toplevel = tk.Misc._winfo_toplevel = _toplevel


class Sheet(tk.Frame):
    def __init__(self, parent, *, side: bool = False, **options):
        self.owner = getattr(parent, "_sheet", None)
        host = self.host = _top(parent)
        self.side, self.want, self.closers, self.back_to = side, None, {}, host.focus_get()
        self.sheets: list[Sheet] = []
        self._gone, self.asked = False, None
        cover = self.cover = tk.Frame(host, bg=theme.BG)
        super().__init__(cover, **{"bg": theme.BG, **options})
        self._sheet = cover._sheet = self
        self.bindtags((str(self), "Frame", "all"))
        px = lambda value: theme.px(host, value)
        head = self.head = tk.Frame(cover, bg=theme.BG)
        head.place(x=0, y=0, relwidth=1)
        self.back = ttk.Button(head, text="✕  Fechar" if side else "←  Voltar", command=self.leave, style="Bg.TButton")
        self.back.pack(side="right" if side else "left", padx=px(12), pady=px(8))
        self.name = tk.Label(head, bg=theme.BG, fg=theme.TEXT, font=theme.BOLD, anchor="w")
        self.name.pack(side="left", padx=(px(12) if side else 0, px(12)))
        self.line = tk.Frame(cover, bg=theme.BORDER, height=1)
        self.edge = tk.Frame(cover, bg=theme.BORDER, width=1)
        if self.owner is not None:
            self.owner.sheets.append(self)
        cover.bind("<Configure>", lambda _event: self.arrange())
        self.bind("<Escape>", lambda _event: self.leave())
        self.bind("<Tab>", lambda event: self.walk(event, 1))
        self.bind("<Shift-Tab>", lambda event: self.walk(event, -1))
        self.shown = False
        self.deiconify()
        self.focus_set()

    # -- lugar e tamanho
    def room(self) -> tuple[int, int]:
        self.host.update_idletasks()
        wide, tall = self.host.winfo_width(), self.host.winfo_height()
        if wide < 50:  # a janela principal ainda não apareceu
            wide, tall = self.host.winfo_reqwidth(), self.host.winfo_reqheight()
        return max(200, wide), max(200, tall - self.head.winfo_reqheight())

    def winfo_screenwidth(self) -> int:
        return self.room()[0]

    def winfo_screenheight(self) -> int:
        return self.room()[1]

    def arrange(self) -> None:
        if self._gone:
            return
        wide, tall = self.cover.winfo_width(), self.cover.winfo_height()
        top = self.head.winfo_reqheight()
        if wide < 10:
            return
        self.line.place(x=0, y=top, relwidth=1, height=1)
        if self.side:
            self.edge.place(x=0, y=0, relheight=1, width=1)
            self.place(x=1, y=top + 1, width=wide - 1, height=tall - top - 1)
            return
        if self.want is None:  # sem tamanho pedido: acompanha o conteúdo, sem passar da janela
            low, high = super().winfo_reqwidth(), super().winfo_reqheight()
            self.place(x=wide // 2, y=top + 1 + max(0, (tall - top - high) // 3), anchor="n",
                       width=wide if low > wide else "", height=tall - top - 1 if high > tall - top - 1 else "")
            if (low, high) != self.asked:
                self.asked = low, high
                self.after(60, self.arrange)
            return
        low, high = self.want
        full = (low >= wide * FULL or high >= (tall - top) * FULL)
        low, high = min(low, wide), min(high, tall - top - 1)
        if full and low >= wide * .55:
            self.place(x=0, y=top + 1, width=wide, height=tall - top - 1, anchor="nw")
        elif full:  # coluna estreita e alta: fica no meio, sem esticar
            self.place(x=(wide - low) // 2, y=top + 1, width=low, height=tall - top - 1, anchor="nw")
        else:
            self.place(x=(wide - low) // 2, y=top + 1 + max(0, (tall - top - high) // 3), width=low, height=high, anchor="nw")

    def geometry(self, text: str | None = None) -> str:
        found = re.match(r"(\d+)x(\d+)", text or "")
        if found:
            self.want = int(found[1]), int(found[2])
            if self.side and self.shown:
                self.deiconify()
        elif text == "":
            self.want = None
        if text is not None:
            self.arrange()
        return f"{self.winfo_width()}x{self.winfo_height()}+0+0"

    wm_geometry = geometry

    # -- o que uma janela responde
    def title(self, text: str | None = None) -> str:
        if text is not None:
            self.name.configure(text=text)
        return self.name.cget("text")

    wm_title = title

    def protocol(self, name: str = "", action=None) -> None:
        if action is not None:
            self.closers[name] = action

    def leave(self) -> str:
        self.closers.get("WM_DELETE_WINDOW", self.destroy)()
        return "break"

    def withdraw(self) -> None:
        self.shown = False
        self.cover.place_forget()

    def deiconify(self) -> None:
        self.shown = True
        if self.side:
            wide = min(max(self.want[0] if self.want else 0, theme.px(self.host, 300)), round(self.host.winfo_width() * .6) or 400)
            self.cover.place(relx=1, y=0, anchor="ne", width=wide, relheight=1)
        else:
            self.cover.place(x=0, y=0, relwidth=1, relheight=1)
        tk.Misc.lift(self.cover)
        self.after_idle(self.arrange)

    def lift(self, _above=None) -> None:
        self.deiconify()

    tkraise = lift

    def state(self, new: str | None = None) -> str:
        if new == "withdrawn":
            self.withdraw()
        elif new:
            self.deiconify()
        return "normal" if self.shown else "withdrawn"

    def _nothing(self, *_args, **_more) -> None:
        """Coisas que só fazem sentido numa janela solta."""

    transient = resizable = minsize = maxsize = attributes = iconphoto = iconbitmap = overrideredirect = wm_attributes = _nothing
    grab_set = grab_release = _nothing  # a página já cobre o que está atrás

    def focus_force(self) -> None:
        self.focus_set()

    def walk(self, event, step: int) -> str | None:
        """Tab anda só pelas peças da página, sem ir parar no que ficou atrás dela."""
        if isinstance(event.widget, tk.Text) and event.widget.winfo_exists() and str(event.widget.cget("state")) == "normal" and step > 0 and not event.widget.bind("<Tab>"):
            return None
        found = []

        def look(widget) -> None:
            for child in widget.winfo_children():
                if isinstance(child, (tk.Toplevel, tk.Menu)) or not child.winfo_ismapped():
                    continue
                try:
                    takes = self.tk.call("tk::FocusOK", str(child))
                except tk.TclError:
                    takes = 0
                if str(takes) == "1":
                    found.append(child)
                look(child)
        look(self)
        if found:
            now = found.index(event.widget) if event.widget in found else (-1 if step > 0 else 0)
            found[(now + step) % len(found)].focus_set()
        return "break"

    def destroy(self) -> None:
        if self._gone:
            return
        self._gone = True
        for sheet in list(self.sheets):
            sheet.destroy()
        if self.owner is not None and self in self.owner.sheets:
            self.owner.sheets.remove(self)
        back, cover = self.back_to, self.cover
        super().destroy()
        try:
            cover.destroy()
            (back if back is not None and back.winfo_exists() else self.owner or self.host).focus_set()
        except tk.TclError:
            pass  # a janela principal está fechando


def ask(title: str, prompt: str, *, parent, initialvalue: str = "") -> str | None:
    """Pergunta um texto curto dentro da própria janela."""
    sheet = Sheet(parent)
    theme.window(sheet, title)
    px, answer = lambda value: theme.px(sheet, value), []
    tk.Label(sheet, text=prompt, bg=theme.BG, fg=theme.TEXT, font=theme.BODY, anchor="w").pack(fill="x", padx=px(16), pady=(px(16), px(6)))
    entry = ttk.Entry(sheet, font=theme.BODY)
    entry.insert(0, initialvalue)
    entry.pack(fill="x", padx=px(16))

    def good(_event=None) -> str:
        answer.append(entry.get())
        sheet.destroy()
        return "break"
    row = tk.Frame(sheet, bg=theme.BG)
    row.pack(fill="x", padx=px(16), pady=px(16))
    ttk.Button(row, text="Pronto", command=good, style="Bg.Primary.TButton").pack(side="right")
    ttk.Button(row, text="Cancelar", command=sheet.destroy, style="Bg.Ghost.TButton").pack(side="right", padx=(0, px(8)))
    entry.bind("<Return>", good)
    theme.fit(sheet, 420)
    entry.focus_set()
    sheet.wait_window(sheet)
    return answer[0] if answer else None
