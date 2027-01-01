"""Página "Início": o que dá para fazer e o que ficou pela metade.

Nada pesado aqui: a lista do que foi guardado é lida fora da janela, direto dos arquivos.
"""
from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
from threading import Thread
import tkinter as tk

from PIL import Image, ImageOps

import reels_theme as theme

MOST = 6
# (nome, explicação, ícone, ação)
ACTIONS = (("Criar um Reel", "Junte vídeos e fotos num vídeo pronto.", "video", "edit"),
           ("Cortar um vídeo", "Tire pedaços e ajuste o tamanho.", "cut", "cut"),
           ("Editar uma foto", "Filtros, textos e figurinhas.", "photo", "photo"),
           ("Gravar a tela", "Grave o que aparece no computador.", "record", "record"),
           ("Buscar ideias", "Veja o que está em alta.", "idea", "ideas"))


def _read(file: Path) -> dict:
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def cuts_using(root: Path, video: Path) -> bool:
    """Há um corte guardado pela metade que usa este vídeo?"""
    wanted = os.path.normcase(os.path.abspath(video))
    for file in (Path(root) / "Projetos" / "Cortes").glob("*.json"):
        try:
            if any(os.path.normcase(os.path.abspath(item["path"])) == wanted for item in _read(file)["videos"]):
                return True
        except (KeyError, TypeError):
            continue
    return False


def saved_work(root: Path, most: int | None = MOST) -> list[dict]:
    """Fotos e cortes guardados, do mais novo para o mais velho: os por terminar e, depois, os já salvos (``done``)."""
    found = []
    for file in (Path(root) / "Projetos" / "Fotos").glob("*/projeto.json"):
        data = _read(file)
        try:
            item = {"kind": "photo", "key": file.parent.name, "name": Path(data["foto"]).name,
                    "when": file.stat().st_mtime, "picture": None, "done": bool(data.get("pronta"))}
        except (OSError, KeyError, TypeError):
            continue
        try:
            with Image.open(file.parent / "mini.jpg") as opened:
                item["picture"] = opened.convert("RGB")
        except (OSError, ValueError):
            pass
        found.append(item)
    for file in (Path(root) / "Projetos" / "Cortes").glob("*.json"):
        data = _read(file)
        try:
            if data["versao"] != 1:  # o mesmo formato que reels_cut_draft aceita (sem carregar o NumPy aqui)
                continue
            video = Path(data["videos"][0]["path"])
            found.append({"kind": "cut", "key": file, "name": video.name, "video": video,
                          "when": float(data.get("quando") or file.stat().st_mtime), "picture": None, "done": bool(data.get("pronto"))})
        except (OSError, KeyError, TypeError, ValueError, IndexError):
            continue
        try:
            with Image.open(file.with_suffix(".mini.jpg")) as opened:  # a miniatura que o corte guardou
                found[-1]["picture"] = opened.convert("RGB")
        except (OSError, ValueError):
            pass
    found.sort(key=lambda item: item["when"], reverse=True)
    return [item for done in (False, True) for item in [item for item in found if item["done"] == done][:most]]


class HomePage:
    def __init__(self, studio, page: tk.Frame):
        self.studio = studio
        px = studio.px
        self.others: list[dict] = []
        self.cards: list[tuple] = []  # (quadro, botão, item)
        self.columns = 0
        self.ticket = None
        self.shown_keys = None

        self.scroll = theme.ScrollPage(page)
        self.scroll.pack(fill="both", expand=True)
        body = tk.Frame(self.scroll.inner, bg=theme.BG)
        body.pack(fill="x", padx=px(16), pady=(px(14), px(16)))
        studio.label(body, "O que você quer fazer?", size=16, bg=theme.BG, bold=True).pack(anchor="w", pady=(0, px(10)))
        tiles = tk.Frame(body, bg=theme.BG)
        tiles.pack(fill="x")
        self.tiles = []
        for index, (title, detail, name, action) in enumerate(ACTIONS):
            tiles.grid_columnconfigure(index, weight=1, uniform="tile")
            cell = tk.Frame(tiles, bg=theme.BG)
            cell.grid(row=0, column=index, sticky="nsew", padx=(0 if index == 0 else px(10), 0))
            button = studio.button(cell, title, lambda chosen=action: self.go(chosen),
                                   style="HomeMain.TButton" if index == 0 else "Home.TButton")
            picture = theme.icon(button, name, "ACCENT_MARK", 34)
            if picture is not None:
                button.configure(image=picture, compound="top")
            button.pack(fill="x")
            words = studio.flow(cell, detail, bg=theme.BG)
            words.configure(anchor="center", justify="center")
            words.pack(fill="x", pady=(px(6), 0))
            self.tiles.append(button)

        from reels_calendar_window import HomePosts
        self.posts = HomePosts(studio, body)  # "Para postar", do calendário

        head = tk.Frame(body, bg=theme.BG)
        head.pack(fill="x", pady=(px(22), px(8)))
        studio.label(head, "Continuar de onde parei", size=12, bg=theme.BG, bold=True).pack(side="left")
        self.clear_all = studio.button(head, "Limpar tudo", self.forget_all, style="Bg.Ghost.TButton")
        self.hover = None  # cartão com o mouse em cima, para a tecla Delete
        studio.window.bind("<Delete>", self.delete_key, add="+")
        self.grid = tk.Frame(body, bg=theme.BG)
        self.grid.pack(fill="x")
        self.done_title = tk.Frame(self.grid, bg=theme.BG)
        studio.label(self.done_title, "Já salvas", size=12, bg=theme.BG, bold=True).pack(side="left")
        studio.label(self.done_title, "Clique para mexer de novo. As prontas continuam na sua pasta.", color=theme.MUTED, bg=theme.BG).pack(
            side="left", padx=(px(10), 0))
        self.grid.bind("<Configure>", lambda _event: self.place())
        self.grid.bind("<<ReelsTheme>>", lambda _event: self.paint())
        self.empty = tk.Frame(body, bg=theme.BG)
        studio.label(self.empty, "Nada pela metade. O que você parar no meio aparece aqui.", color=theme.MUTED,
                     bg=theme.BG).pack(side="left")
        studio.button(self.empty, "Criar um Reel", lambda: self.go("edit"), style="Bg.TButton").pack(
            side="left", padx=(px(12), 0))

    def go(self, action: str) -> None:
        if action == "record":
            self.studio.record_screen()
        else:
            self.studio.show_page(action)

    # -- continuar --------------------------------------------------------
    def refresh(self) -> None:
        """Mostra o Reel em andamento na hora e lê o resto fora da janela."""
        self.posts.refresh()
        self.build()
        ticket = self.ticket = object()
        box: list = []
        root = self.studio.root
        Thread(target=lambda: box.append(saved_work(root)), daemon=True).start()

        def wait() -> None:
            if ticket is not self.ticket:
                return
            if box:
                self.others = box[0]
                self.build()
            else:
                self.studio.window.after(80, wait)

        self.studio.window.after(80, wait)

    def reel(self) -> dict | None:
        studio = self.studio
        if not studio.parts:
            return None
        name = studio.project_title.get().strip() or studio.parts[0].name
        count = "1 arquivo" if len(studio.parts) == 1 else f"{len(studio.parts)} arquivos"
        return {"kind": "reel", "key": "reel", "name": name, "video": studio.parts[0], "when": None, "detail": count,
                "picture": None}

    def build(self) -> None:
        reel = self.reel()
        items = ([reel] if reel else []) + [item for item in self.others if not item["done"]][:MOST - bool(reel)] + [
            item for item in self.others if item["done"]]
        keys = [(item["kind"], str(item["key"]), item["name"], item["when"], item.get("detail")) for item in items]
        if keys == self.shown_keys:
            self.paint()
            return
        self.shown_keys = keys
        for cell, _button, _item in self.cards:
            cell.destroy()
        self.cards, self.columns = [], 0
        studio = self.studio
        for item in items:
            cell = tk.Frame(self.grid, bg=theme.BG)
            button = studio.button(cell, "", lambda chosen=item: self.resume(chosen), style="Saved.TButton")
            button.pack(fill="x")
            close = tk.Label(cell, text="×", font=theme.BODY, bg=theme.INPUT, fg=theme.TEXT, cursor="hand2",
                             padx=studio.px(6), pady=0)
            close.bind("<Button-1>", lambda _event, chosen=item: self.forget(chosen))
            button.close, button.send = close, None
            if item["kind"] != "reel":
                button.send = tk.Label(cell, text="Mandar", font=theme.BODY, bg=theme.INPUT, fg=theme.TEXT, cursor="hand2",
                                       padx=studio.px(8), pady=0)
                button.send.bind("<Button-1>", lambda _event, chosen=item: self.send(chosen))
                theme.tooltip(button.send, "Cria um arquivo para outra pessoa continuar editando")
            for widget in filter(None, (cell, button, close, button.send)):
                widget.bind("<Enter>", lambda _event, b=button, chosen=item: self.enter(b, chosen), add="+")
                widget.bind("<Leave>", lambda _event, b=button, c=cell: self.studio.window.after(
                    30, self.leave, c, b), add="+")
            button.bind("<Button-3>", lambda event, chosen=item: self.menu(event, chosen))
            if item["kind"] == "reel":
                again = studio.button(cell, "Começar do zero", self.start_over, style="Bg.Ghost.TButton")
                again.pack(anchor="e", pady=(studio.px(4), 0))
                if studio.busy:
                    again.configure(state="disabled")
            self.cards.append((cell, button, item))
        waiting = sum(not item.get("done") for item in items)
        if waiting > 1:
            self.clear_all.pack(side="right")
        else:
            self.clear_all.pack_forget()
        self.empty.pack_forget()
        self.grid.pack_forget()
        if not waiting:
            self.empty.pack(anchor="w", pady=(0, studio.px(10)))
        if items:
            self.grid.pack(fill="x")
        self.paint()
        self.place()

    def place(self) -> None:
        width = self.grid.winfo_width()
        columns = max(1, min(3, width // self.studio.px(280))) if width > 1 else 3
        if columns == self.columns or not self.cards:
            return
        self.columns = columns
        for column in range(3):
            self.grid.grid_columnconfigure(column, weight=1 if column < columns else 0,
                                           uniform="saved" if column < columns else "")
        row, ready = 0, [card for card in self.cards if card[2].get("done")]
        self.done_title.grid_forget()
        for group in ([card for card in self.cards if not card[2].get("done")], ready):
            if group is ready and group:
                self.done_title.grid(row=row, column=0, columnspan=columns, sticky="w", pady=(self.studio.px(8), self.studio.px(8)))
                row += 1
            for index, (cell, _button, _item) in enumerate(group):
                cell.grid(row=row + index // columns, column=index % columns, sticky="new",
                          padx=(0 if index % columns == 0 else self.studio.px(10), 0), pady=(0, self.studio.px(10)))
            row += -(-len(group) // columns)

    def paint(self) -> None:
        """Miniaturas e textos; chamado de novo quando uma miniatura fica pronta."""
        studio = self.studio
        size = (studio.px(54), studio.px(68))
        today = datetime.now().date()
        for _cell, button, item in self.cards:
            image = item["picture"]
            if image is None and item.get("video") is not None:
                found = studio.thumbnails.get(item["video"], studio.tools)
                image = found[0] if found else None
            tile = ImageOps.fit(image, size, Image.LANCZOS).convert("RGBA") if image is not None else \
                Image.new("RGBA", size, theme.INPUT)
            if image is None:
                mark = theme.glyph("photo" if item["kind"] == "photo" else "video", theme.MUTED, size[0] // 2)
                if mark is not None:
                    tile.alpha_composite(mark, ((size[0] - mark.width) // 2, (size[1] - mark.height) // 2))
            tile.putalpha(theme.rounded(*size, studio.px(6), "#ffffff").getchannel("A"))
            button.picture = theme.photo(button, tile)
            kind = {"reel": "Reel", "photo": "Foto", "cut": "Corte de vídeo"}[item["kind"]]
            if item["when"] is None:
                detail = f"{kind} · {item['detail']}"
            else:
                moment = datetime.fromtimestamp(item["when"])
                day = "hoje" if moment.date() == today else moment.strftime("%d/%m")
                detail = f"{kind} · {day}, {moment:%H:%M}"
            name = item["name"] if len(item["name"]) <= 24 else item["name"][:23] + "…"
            button.configure(image=button.picture, compound="left", text=f"   {name}\n   {detail}")

    def resume(self, item: dict) -> None:
        studio = self.studio
        if item["kind"] == "reel":
            studio.show_page("edit")
        elif item["kind"] == "photo":
            studio.show_page("photo")
            studio.photo_page.resume(item["key"])
        else:
            studio.show_page("cut")
            resume = getattr(studio.cutter, "resume", None)  # ligação com o "continuar" da aba Cortar
            if resume is not None and studio.cutter.job is None and not studio.cutter.keep_changes():
                resume(item["key"])

    def send(self, item: dict) -> None:
        """Abre a edição e já cria o arquivo para mandar."""
        if item["kind"] == "cut":
            self.resume(item)
            cutter = self.studio.cutter

            def when(tries: int = 300) -> None:
                if cutter.ready() and cutter.draft_path is not None and cutter.restore is None:
                    cutter.send()
                elif tries and cutter.job is not None:
                    cutter.window.after(100, lambda: when(tries - 1))

            cutter.window.after(300, when)
            return
        self.studio.show_page("photo")
        page = self.studio.photo_page
        if page.draft == item["key"] and page.state is not None:
            page.send()
        elif page.job is None:
            page.resume(item["key"])
            page.send_next = item["key"] if page.job == "resume" else None

    # -- excluir ----------------------------------------------------------
    def enter(self, button, item: dict) -> None:
        self.hover = item
        button.close.place(in_=button, relx=1.0, x=-self.studio.px(4), y=self.studio.px(4), anchor="ne")
        button.close.lift()
        if button.send is not None:
            button.send.place(in_=button, relx=1.0, rely=1.0, x=-self.studio.px(4), y=-self.studio.px(4), anchor="se")
            button.send.lift()

    def leave(self, cell, button) -> None:
        if not cell.winfo_exists():
            return
        under = cell.winfo_containing(*cell.winfo_pointerxy())
        if under is None or not (str(under) + ".").startswith(str(cell) + "."):
            button.close.place_forget()
            if button.send is not None:
                button.send.place_forget()
            self.hover = None

    def menu(self, event, item: dict) -> None:
        menu = self.context = tk.Menu(self.studio.window, tearoff=False, font=theme.BODY, bg=theme.INPUT,
                                      fg=theme.TEXT, activebackground=theme.ACCENT_MARK, activeforeground="white")
        menu.add_command(label="Continuar", command=lambda: self.resume(item))
        if item["kind"] != "reel":
            menu.add_command(label="Mandar para alguém", command=lambda: self.send(item))
        menu.add_command(label="Excluir desta lista", command=lambda: self.forget(item))
        menu.tk_popup(event.x_root, event.y_root)

    def delete_key(self, _event) -> None:
        window = self.studio.window
        if not self.studio.pages["home"].winfo_ismapped():
            return
        focus = window.focus_get()
        item = next((item for _cell, button, item in self.cards if button is focus), self.hover)
        if item is not None and any(item is shown for _cell, _button, shown in self.cards):
            self.forget(item)

    def in_use(self, item: dict) -> str | None:
        """Por que não dá para tirar agora (aberto numa aba), ou None."""
        studio = self.studio
        if item["kind"] == "reel":
            return "O Reel está sendo criado agora. Espere terminar." if studio.busy else None
        if item["kind"] == "photo":
            page = studio.photo_page
            if page is not None and page.draft == item["key"] and page.state is not None:
                return "Essa foto está aberta na aba Editar foto. Abra outra foto lá e depois tire esta da lista."
            return None
        cutter = studio.cutter
        if cutter is None:
            return None
        import reels_cut_draft

        same = lambda path: os.path.normcase(os.path.abspath(path))
        opened = [cutter.draft_path] if cutter.draft_path is not None else []
        if cutter.originals:
            opened.append(reels_cut_draft.path_for(studio.root, cutter.originals[0]))
        if same(item["key"]) in map(same, opened):
            return "Esse vídeo está aberto na aba Cortar. Clique em Cortar outro lá e depois tire da lista."
        return None

    def drop(self, item: dict) -> bool:
        """Apaga só o que foi guardado para continuar; nunca os originais nem os prontos."""
        studio = self.studio
        if item["kind"] == "reel":
            studio.clear_project()
            return True
        if item["kind"] == "photo":
            from reels_photo_drafts import Drafts

            page = studio.photo_page
            drafts = page.drafts if page is not None else Drafts(studio.root)
            drafts.drop(item["key"])
            if page is not None:
                page.last_look = None
            return not (drafts.folder / item["key"] / "projeto.json").exists()
        import reels_cut_draft

        reels_cut_draft.delete(item["key"])
        return not Path(item["key"]).exists()

    def forget(self, item: dict) -> None:
        from tkinter import messagebox

        window, reason = self.studio.window, self.in_use(item)
        if reason:
            messagebox.showinfo("Excluir desta lista", reason, parent=window)
            return
        if not messagebox.askyesno("Excluir desta lista", f"Tirar {item['name']} da lista?\n\n"
                                   "As fotos e vídeos originais não são apagados.", default="no", parent=window):
            return
        if not self.drop(item):
            messagebox.showinfo("Excluir desta lista", "Não consegui tirar da lista agora. Tente de novo.", parent=window)
        self.changed()

    def forget_all(self) -> None:
        from tkinter import messagebox

        reel = self.reel()
        items = ([reel] if reel else []) + [item for item in saved_work(self.studio.root, None) if not item["done"]]
        window = self.studio.window
        if not items or not messagebox.askyesno(
                "Limpar tudo", f"Tirar os {len(items)} itens da lista?\n\n"
                "As fotos e vídeos originais não são apagados.", default="no", parent=window):
            return
        kept = [item["name"] for item in items if self.in_use(item) or not self.drop(item)]
        if kept:
            messagebox.showinfo("Limpar tudo", "Ficaram na lista porque estão abertos ou em uso:\n" +
                                "\n".join(kept[:6]), parent=window)
        self.changed()

    def changed(self) -> None:
        """Atualiza a tela na hora (e os botões Continuar das outras abas)."""
        self.hover = None
        self.others = saved_work(self.studio.root)
        self.build()
        page, cutter = self.studio.photo_page, self.studio.cutter
        if page is not None and page.job is None:
            page.sync()
        if cutter is not None and cutter.job is None:
            cutter.refresh_drafts()

    def start_over(self) -> None:
        from tkinter import messagebox

        if not messagebox.askyesno("Começar do zero", "Esvaziar o Reel que você estava montando?\n\n"
                                   "Os seus arquivos continuam no computador.", default="no", parent=self.studio.window):
            return
        self.studio.clear_project()
        self.build()
