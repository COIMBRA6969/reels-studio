"""Janela "Minha marca": a pessoa monta a marca uma vez, vendo como fica numa foto."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Thread
import tkinter as tk
from tkinter import colorchooser, filedialog, messagebox, ttk

from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageTk

import reels_brand as engine
import reels_sheet
import reels_theme as theme

ROLES = ("Fundo", "Letra", "Destaque")


def example() -> Image.Image:
    """Uma paisagem neutra, para ver a marca sobre claro e escuro."""
    wide, high = 1080, 1350
    sky = Image.linear_gradient("L").resize((wide, high))
    made = Image.composite(Image.new("RGB", (wide, high), "#e9d8c4"), Image.new("RGB", (wide, high), "#7f9fbe"), sky)
    draw = ImageDraw.Draw(made)
    draw.ellipse((690, 210, 930, 450), fill="#fff1cf")
    draw.polygon([(0, 900), (300, 640), (620, 930), (850, 760), (1080, 950), (1080, high), (0, high)], fill="#6d8577")
    draw.polygon([(0, 1090), (380, 900), (760, 1120), (1080, 1000), (1080, high), (0, high)], fill="#3f574f")
    return made


class BrandWindow:
    """``done(marca)`` é chamado depois de Guardar, e com None depois de Apagar."""

    def __init__(self, parent, root, done, photo: Image.Image | None = None):
        self.root, self.done = Path(root), done
        saved = engine.load(self.root)
        self.had = saved is not None
        self.brand = saved or engine.Brand()
        self.photo = example() if photo is None else photo.convert("RGB").copy()
        self.photo.thumbnail((1100, 1350), Image.Resampling.LANCZOS, reducing_gap=3)
        self.events: SimpleQueue = SimpleQueue()
        self.ready_logo = ("", False)  # (arquivo, sem branco) já aberto
        self.wanted_logo = None
        self.pending = None
        self.closed = self.loading = False
        px = self.px = lambda value: theme.px(parent, value)
        top = self.top = reels_sheet.Sheet(parent)
        top.withdraw()
        theme.window(top, "Minha marca")
        top.configure(bg=theme.BG)
        try:
            top.transient(parent.winfo_toplevel())
        except tk.TclError:
            pass

        foot = tk.Frame(top, bg=theme.BG)
        foot.pack(side="bottom", fill="x", padx=px(16), pady=(px(8), px(14)))
        self.keep_button = ttk.Button(foot, text="Guardar", command=self.keep, style="Bg.Primary.TButton")
        self.keep_button.pack(side="right")
        ttk.Button(foot, text="Cancelar", command=self.close, style="Bg.Ghost.TButton").pack(side="right", padx=(0, px(8)))
        if self.had:
            ttk.Button(foot, text="Apagar marca", command=self.erase, style="Bg.Ghost.TButton").pack(side="left", padx=(0, px(10)))
        self.told = tk.StringVar(master=top, value="Preencha só o que quiser. Depois é um clique para usar.")
        self.told_label = tk.Label(foot, textvariable=self.told, bg=theme.BG, fg=theme.MUTED, font=theme.BODY, anchor="w", justify="left", width=1)
        self.told_label.pack(side="left", fill="x", expand=True)
        theme.autowrap(self.told_label)

        side = tk.Frame(top, bg=theme.BG, width=px(540))
        side.pack(side="right", fill="y", padx=(px(8), px(10)), pady=(px(14), 0))
        side.pack_propagate(False)
        self.scroll = theme.ScrollPage(side)
        self.scroll.pack(fill="both", expand=True)
        columns = []
        for index in range(2):
            self.scroll.inner.grid_columnconfigure(index, weight=1, uniform="colunas")
            column = tk.Frame(self.scroll.inner, bg=theme.BG)
            column.grid(row=0, column=index, sticky="new", padx=px(7))
            columns.append(column)
        left, right = columns

        self.heading(left, "Logo", 0)
        row = tk.Frame(left, bg=theme.BG)
        row.pack(fill="x")
        self.logo_button = ttk.Button(row, text="Escolher logo…", command=self.pick_logo, style="Bg.TButton")
        self.logo_button.pack(side="left", fill="x", expand=True)
        self.drop_button = ttk.Button(row, text="Tirar", command=self.drop_logo, style="Bg.Ghost.TButton")
        self.drop_button.pack(side="left", padx=(px(6), 0))
        self.white = tk.BooleanVar(master=top, value=self.brand.no_white)
        self.white_box = ttk.Checkbutton(left, text="Tirar o fundo branco do logo", variable=self.white, command=self.switch_white,
                                         style="Bg.TCheckbutton")
        self.white_box.pack(anchor="w", pady=(px(8), 0))

        self.heading(left, "Cores")
        self.swatches = tk.Canvas(left, height=px(62), bg=theme.BG, highlightthickness=0, cursor="hand2", width=px(220))
        self.swatches.pack(fill="x")
        self.swatches.bind("<Button-1>", self.pick_color)
        self.swatches.bind("<Configure>", lambda _event: self.draw_colors())
        self.from_logo = ttk.Button(left, text="Pegar as cores do logo", command=self.take_colors, style="Bg.TButton")
        self.from_logo.pack(fill="x", pady=(px(6), 0))

        self.heading(left, "Letra")
        self.font_name = tk.StringVar(master=top)
        tk.Label(left, textvariable=self.font_name, bg=theme.BG, fg=theme.MUTED, font=theme.BODY, anchor="w", width=1).pack(fill="x", pady=(0, px(4)))
        ttk.Button(left, text="Escolher letra…", command=self.pick_font, style="Bg.TButton").pack(fill="x")

        self.heading(right, "Seu @", 0)
        self.handle = self.field(right, self.brand.handle)
        self.heading(right, "Rodapé (se quiser)")
        self.footer = self.field(right, self.brand.footer)
        theme.tooltip(self.footer[1], "Uma linha curta embaixo do @. Exemplo: seu bairro, telefone ou frase.")

        self.heading(right, "Onde fica")
        self.corner = tk.StringVar(master=top, value=self.brand.corner)
        box = tk.Frame(right, bg=theme.BG)
        box.pack(fill="x")
        for value, name in engine.CORNERS.items():
            ttk.Radiobutton(box, text=name, value=value, variable=self.corner, command=self.changed, style="Bg.Segment.TRadiobutton").pack(fill="x", pady=1)

        self.size = self.slider(right, "Tamanho", 8, 45, self.brand.size)
        self.fade = self.slider(right, "Transparência", 0, 80, self.brand.fade, "%")

        self.view = tk.Canvas(top, bg="black", highlightthickness=0, width=px(320), height=px(440))
        self.view.pack(side="left", fill="both", expand=True, padx=(px(16), 0), pady=(px(14), 0))
        self.view.bind("<Configure>", lambda _event: self.request())

        top.bind("<Escape>", lambda _event: self.close())
        top.protocol("WM_DELETE_WINDOW", self.close)
        top.take = lambda photos, _videos, _sounds: self.use_logo(photos[0] if photos else "")
        self.show_font()
        self.sync()
        self.open_logo()
        theme.fit(top, 900, 620, parent=parent.winfo_toplevel())
        top.deiconify()
        self.poll()

    # -- peças da tela
    def heading(self, parent, text: str, above: int = 12) -> None:
        tk.Label(parent, text=text, bg=theme.BG, fg=theme.TEXT, font=theme.BOLD, anchor="w").pack(fill="x", pady=(self.px(above), self.px(4)))

    def field(self, parent, value: str):
        variable = tk.StringVar(master=self.top, value=value)
        entry = ttk.Entry(parent, textvariable=variable, font=theme.BODY, width=10)
        entry.pack(fill="x")
        variable.trace_add("write", lambda *_args: self.changed())
        return variable, entry

    def slider(self, parent, name: str, low: int, high: int, value: int, unit: str = ""):
        head = tk.Frame(parent, bg=theme.BG)
        head.pack(fill="x", pady=(self.px(10), 0))
        tk.Label(head, text=name, bg=theme.BG, fg=theme.TEXT, font=theme.BODY).pack(side="left")
        shown = tk.StringVar(master=self.top, value=f"{value}{unit}")
        tk.Label(head, textvariable=shown, bg=theme.BG, fg=theme.MUTED, font=theme.BODY).pack(side="right")
        made = ttk.Scale(parent, from_=low, to=high, orient="horizontal", style="Horizontal.TScale", value=value)

        def moved(number) -> None:
            shown.set(f"{round(float(number))}{unit}")
            self.changed()

        made.configure(command=moved)
        made.pack(fill="x")
        theme.seek_bar(made)
        return made

    def tell(self, text: str, wrong: bool = False) -> None:
        self.told.set(text)
        self.told_label.configure(fg=theme.TEXT if wrong else theme.MUTED)

    # -- mudanças
    def now(self) -> engine.Brand:
        return replace(self.brand, handle=self.handle[0].get(), footer=self.footer[0].get(), corner=self.corner.get(),
                       size=round(float(self.size.get())), fade=round(float(self.fade.get())), no_white=self.white.get())

    def changed(self) -> None:
        if hasattr(self, "fade"):
            self.request()

    def sync(self) -> None:
        has = bool(self.brand.logo)
        self.logo_button.configure(text="Trocar logo…" if has else "Escolher logo…")
        for widget in (self.drop_button, self.white_box, self.from_logo):
            widget.state(["!disabled" if has else "disabled"])
        self.keep_button.state(["disabled" if self.loading else "!disabled"])

    def pick_logo(self) -> None:
        name = filedialog.askopenfilename(parent=self.top, title="Escolha o seu logo",
                                          filetypes=(("Imagens", "*.png *.jpg *.jpeg *.webp *.bmp *.gif"), ("Todos", "*.*")))
        self.use_logo(name)

    def use_logo(self, name) -> bool:
        if name:
            name = str(name)
            self.previous = self.brand.logo
            self.brand = replace(self.brand, logo=name)
            self.open_logo(new=True)
        return bool(name)

    def drop_logo(self) -> None:
        self.brand = replace(self.brand, logo="")
        self.open_logo()

    def switch_white(self) -> None:
        self.open_logo(asked=self.white.get())

    def open_logo(self, new: bool = False, asked: bool = False) -> None:
        """Abre (e limpa) o logo fora da linha da janela."""
        brand = replace(self.brand, no_white=self.white.get())
        self.wanted_logo = brand.logo, brand.no_white
        self.loading = bool(brand.logo)
        self.sync()
        if not brand.logo:
            self.ready_logo = self.wanted_logo
            self.request()
            return
        self.tell("Abrindo o logo…")
        events, wanted = self.events, self.wanted_logo

        def run() -> None:
            picture = engine.logo_picture(brand)
            white = None
            if picture is not None and asked:
                white = engine.border_color(engine.read_logo(brand.logo)) is not None
            events.put((wanted, picture is not None, new, white))
        Thread(target=run, daemon=True).start()

    def arrived(self, wanted, good: bool, new: bool, white) -> None:
        if wanted != self.wanted_logo:
            return
        self.loading = False
        if not good:
            self.brand = replace(self.brand, logo=getattr(self, "previous", "") if new else "")
            self.tell("Não consegui abrir essa imagem. Escolha outra.", True)
            if self.brand.logo:
                self.wanted_logo = self.ready_logo = self.brand.logo, self.white.get()
        else:
            self.ready_logo = wanted
            if white is False:
                self.tell("A beirada deste logo não é branca, então não há o que tirar.", True)
            elif white:
                self.tell("Fundo branco tirado. Veja na foto se ficou bom.")
            else:
                self.tell("Veja na foto como fica.")
        self.sync()
        self.request()

    def take_colors(self) -> None:
        picture = None if self.loading else engine.logo_picture(self.now())
        if picture is not None:
            self.brand = replace(self.brand, colors=engine.colors_of(picture))
            self.draw_colors()
            self.request()
            self.tell("Cores tiradas do logo. Clique numa delas se quiser mudar.")

    def draw_colors(self) -> None:
        view, px = self.swatches, self.px
        view.delete("all")
        wide = max(px(180), view.winfo_width()) / 3
        for index, (role, color) in enumerate(zip(ROLES, self.brand.colors)):
            view.create_rectangle(index * wide + 2, 2, (index + 1) * wide - 4, px(40), fill=color, outline=theme.EDGE)
            view.create_text((index + .5) * wide - 1, px(52), text=role, fill=theme.TEXT, font=theme.BODY)

    def pick_color(self, event) -> None:
        index = min(2, max(0, int(event.x / (max(self.px(180), self.swatches.winfo_width()) / 3))))
        picked = colorchooser.askcolor(self.brand.colors[index], parent=self.top, title=f"Cor: {ROLES[index].lower()}")[1]
        if picked:
            colors = list(self.brand.colors)
            colors[index] = picked
            self.brand = replace(self.brand, colors=tuple(colors))
            self.draw_colors()
            self.request()

    def show_font(self) -> None:
        self.font_name.set(self.brand.font or "Montserrat (a do app)")

    def pick_font(self) -> None:
        from reels_font_window import FontWindow
        now = self.now()
        self.font_window = FontWindow(self.top, self.root, self.brand.font, now.handle or "Sua marca 123", self.use_font)

    def use_font(self, name: str) -> None:
        if not self.closed:
            self.brand = replace(self.brand, font=name)
            self.show_font()
            self.request()

    # -- prévia
    def request(self) -> None:
        if self.pending is None and not self.closed:
            self.pending = self.top.after(30, self.paint)

    def paint(self) -> None:
        self.pending = None
        view, px = self.view, self.px
        width, height = view.winfo_width(), view.winfo_height()
        if width < 60 or height < 160:
            return
        brand, strip = self.now(), px(84)
        if (brand.logo, brand.no_white) != self.ready_logo:
            brand = replace(brand, logo="")  # ainda abrindo
        photo = ImageOps.contain(self.photo, (width - px(16), height - strip - px(20)), Image.Resampling.BILINEAR).copy()
        for _kind, image, percent, x, y in engine.pieces(self.root, brand, photo.size):
            side = max(12, round(min(photo.size) * percent / 100))
            piece = ImageOps.contain(image, (side, side * 3), Image.Resampling.LANCZOS)
            photo.paste(piece, (round(x * photo.width - piece.width / 2), round(y * photo.height - piece.height / 2)), piece)
        self.shown = ImageTk.PhotoImage(photo, master=self.top)
        self.sample = ImageTk.PhotoImage(self.sample_of(brand, max(px(220), photo.width), strip), master=self.top)
        view.delete("all")
        top = max(px(8), (height - photo.height - strip - px(8)) // 2)  # juntos, no meio
        view.create_image(width // 2, top, anchor="n", image=self.shown)
        view.create_image(width // 2, top + photo.height + px(8), anchor="n", image=self.sample)

    def sample_of(self, brand: engine.Brand, width: int, height: int) -> Image.Image:
        """Uma amostra das cores e da letra, como nos modelos."""
        back, ink, accent = engine.tidy(brand).colors
        made = Image.new("RGB", (width, height), back)
        draw = ImageDraw.Draw(made)
        path = engine.font_path(self.root, brand.font)
        for text, color, size, at in (("Seu título aqui", ink, height * .4, height * .34), ("Assim ficam os modelos", accent, height * .2, height * .76)):
            size = round(size)
            try:
                font = ImageFont.truetype(str(path), size)
            except OSError:
                font = ImageFont.truetype(str(engine.SPARE_FONT), size)
            while size > 8 and font.getlength(text) > width - 16:
                size -= 1
                font = font.font_variant(size=size)
            draw.text((width / 2, at), text, font=font, fill=color, anchor="mm")
        return made

    # -- fim
    def poll(self) -> None:
        if self.closed:
            return
        try:
            while True:
                self.arrived(*self.events.get_nowait())
        except Empty:
            pass
        self.top.after(60, self.poll)

    def keep(self) -> None:
        if self.loading:
            return
        try:
            made = engine.save(self.root, self.now())
        except (OSError, ValueError, SyntaxError):
            self.tell("Não consegui guardar. Confira o logo e se há espaço no disco.", True)
            return
        self.close()
        self.done(made)

    def erase(self) -> None:
        if not messagebox.askyesno("Apagar marca", "Apagar a marca guardada?\n\nFotos e vídeos já salvos não mudam.", default="no", parent=self.top):
            return
        try:
            engine.clear(self.root)
        except OSError:
            self.tell("Não consegui apagar.", True)
            return
        self.close()
        self.done(None)

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            self.top.destroy()


def show(holder, parent, root, done, photo: Image.Image | None = None) -> BrandWindow:
    """Uma janela só por tela: se já está aberta, traz para a frente."""
    window = getattr(holder, "brand_window", None)
    if window is not None and not window.closed and window.top.winfo_exists():
        window.done = done
        window.top.lift()
        window.top.focus_force()
        return window
    holder.brand_window = BrandWindow(parent, root, done, photo)
    return holder.brand_window
