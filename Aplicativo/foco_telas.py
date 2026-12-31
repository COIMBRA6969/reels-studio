"""Peças do Foco que só aparecem quando a pessoa pede: a câmera na tela, os desenhos e o corte das pontas."""

from __future__ import annotations

from threading import Event, Thread
import tkinter as tk
from tkinter import ttk

from PIL import Image, ImageDraw

import foco_camera
import foco_desenho as desenho
import foco_gravar as motor
import foco_marcas as marcas
import reels_theme as theme

HOLE = "#010203"  # esta cor fica transparente
TOOLS = {"caneta": "Caneta", "marca": "Marca-texto", "seta": "Seta", "quadro": "Quadro"}
COLORS = {"#ff3b3b": "Vermelho", "#ffd43b": "Amarelo", "#37b24d": "Verde", "#4dabf7": "Azul", "#ffffff": "Branco", "#111111": "Preto"}


def recorded_rect(source) -> tuple[int, int, int, int]:
    """Onde está agora, na tela, o que é gravado."""
    return (source.hwnd and motor.client_rect(source.hwnd)) or source.rect


def camera_side(source, size: str) -> int:
    rect = recorded_rect(source)
    return foco_camera.place(max(64, rect[2]), max(64, rect[3]), size, 1, 1)[2]


def camera_picture(frame: bytes, side: int, shape: str, background: str, cache: dict) -> Image.Image:
    """A câmera com o mesmo recorte e o mesmo aro que vão para o vídeo."""
    key = side, shape
    if key not in cache:
        cache.clear()
        cache[key] = tuple(Image.fromarray(mask) for mask in marcas.shape_masks(side, shape))
    cut, ring = cache[key]
    image = Image.new("RGB", (side, side), background)
    image.paste(Image.frombuffer("RGB", (side, side), frame, "raw", "RGB", 0, 1), (0, 0), cut)
    image.paste("#ffffff", (0, 0, side, side), ring)
    return image.convert("RGBA")


class Bubble(tk.Toplevel):
    """A câmera durante a gravação. Dá para arrastar; esta janela não sai no vídeo, a câmera é colada depois no mesmo lugar."""

    def __init__(self, app, recorder, private, round_window):
        super().__init__(app.window, background="#ffffff")
        self.app, self.recorder, options = app, recorder, recorder.options
        self.side, self.shape, self.size = recorder.camera_side, options.camera_shape, options.camera_size
        self.spot, self.seen, self.cache, self.grip = (options.camera_x, options.camera_y), 0, {}, None
        self.withdraw()
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.view = tk.Label(self, borderwidth=0, background="#ffffff", cursor="fleur")
        self.view.pack()
        self.view.bind("<ButtonPress-1>", self.hold)
        self.view.bind("<B1-Motion>", self.drag)
        self.view.bind("<ButtonRelease-1>", self.drop)
        self.geometry(f"{self.side}x{self.side}")
        round_window(self, self.side if self.shape == "bolinha" else round(self.side * 0.28))
        # Num Windows antigo ela apareceria duas vezes no vídeo: melhor não mostrar.
        self.allowed = private(self) or recorder.source.kind == "janela"
        self.up = False

    def refresh(self) -> None:
        camera = self.recorder.camera
        alive = camera is not None and camera.frame is not None and not camera.over.is_set() and not self.recorder.asleep()
        if not alive or not self.allowed:
            if self.up:
                self.withdraw()
                self.up = False
            self.seen = 0
            return
        if camera.count != self.seen:
            self.seen = camera.count
            self.picture = theme.photo(self, camera_picture(camera.frame, self.side, self.shape, "#ffffff", self.cache))
            self.view.configure(image=self.picture)
        if self.grip is None:
            self.put()
        if not self.up:
            self.deiconify()
            self.up = True
        self.lift()

    def put(self) -> None:
        x, y, width, height = recorded_rect(self.recorder.source)
        left, top, _side = foco_camera.place(max(64, width), max(64, height), self.size, *self.spot)
        where = f"{x + left:+d}{y + top:+d}"
        if where != getattr(self, "where", ""):
            self.where = where
            self.geometry(where)
            self.update_idletasks()  # erguer a janela antes disto faria o Tk esquecer o lugar novo

    def hold(self, event) -> None:
        self.grip = event.x, event.y

    def drag(self, event) -> None:
        if self.grip is None:
            return
        x, y, width, height = recorded_rect(self.recorder.source)
        left, top, side = foco_camera.place(width, height, self.size, (event.x_root - self.grip[0] - x + self.side / 2) / width,
                                            (event.y_root - self.grip[1] - y + self.side / 2) / height)
        self.spot = (left + side / 2) / width, (top + side / 2) / height
        self.recorder.move_camera(*self.spot)
        self.put()

    def drop(self, _event) -> None:
        self.grip = None
        self.app.values["camera_x"], self.app.values["camera_y"] = self.spot  # na próxima vez começa no mesmo lugar
        self.app.keep()


class Board:
    """Desenhar por cima da tela. São três janelas transparentes: marca-texto, traços e a que recebe o mouse.

    Nenhuma sai no vídeo: os desenhos são anotados e refeitos no final, lisos e também quando se grava um programa só.
    """

    def __init__(self, app, recorder, bar, handle, private, round_window, on_close):
        self.app, self.recorder, self.bar, self.on_close = app, recorder, bar, on_close
        self.notes = recorder.drawing()
        self.tool, self.color, self.active, self.items = "caneta", app.values["desenho_cor"], None, []
        x, y, width, height = self.rect = recorded_rect(recorder.source)
        self.layers, hidden = [], True
        for name, alpha in (("marca", marcas.MARKER), ("traço", 1.0), ("mouse", 0.01)):
            layer = tk.Toplevel(app.window, background=HOLE)
            layer.overrideredirect(True)
            layer.geometry(f"{width}x{height}{x:+d}{y:+d}")
            layer.attributes("-topmost", True, "-alpha", alpha)
            canvas = tk.Canvas(layer, background=HOLE if name != "mouse" else "#808080", highlightthickness=0, borderwidth=0)
            canvas.pack(fill="both", expand=True)
            if name != "mouse":
                layer.attributes("-transparentcolor", HOLE)
                window = handle(layer)
                motor.user32.SetWindowLongW(window, -20, motor.user32.GetWindowLongW(window, -20) | 0x080800A0)  # o mouse atravessa
            hidden = private(layer) and hidden
            self.layers.append((layer, canvas))
        # Num Windows antigo os desenhos já saem na gravação da tela: anotar de novo daria desenho em dobro.
        self.write = hidden or recorder.source.kind == "janela"
        top, canvas = self.layers[-1]
        canvas.configure(cursor="pencil")
        canvas.bind("<ButtonPress-1>", self.press)
        canvas.bind("<B1-Motion>", self.drag)
        canvas.bind("<ButtonRelease-1>", self.release)
        self.palette(private, round_window)
        for window in (top, self.panel, bar):
            window.bind("<Escape>", lambda _event: self.close())
            window.bind("<Control-z>", lambda _event: self.undo())
        self.lift()
        top.focus_force()

    def palette(self, private, round_window) -> None:
        p = lambda value: theme.px(self.bar, value)
        panel = self.panel = tk.Toplevel(self.app.window, background=theme.EDGE)
        panel.overrideredirect(True)
        panel.attributes("-topmost", True)
        body = tk.Frame(panel, background=theme.CARD)
        body.pack(padx=1, pady=1)
        row = tk.Frame(body, background=theme.CARD)
        row.pack(padx=p(8), pady=p(6))
        self.tools, self.dots = {}, {}
        for name, text in TOOLS.items():
            self.tools[name] = desenho.RoundButton(row, name, 32, lambda name=name: self.choose(tool=name), background=theme.CARD, kind="liso", tip=text)
            self.tools[name].pack(side="left", padx=p(1))
        tk.Frame(row, background=theme.BORDER, width=1).pack(side="left", fill="y", padx=p(6), pady=p(4))
        for color, text in COLORS.items():
            self.dots[color] = desenho.RoundButton(row, color, 24, lambda color=color: self.choose(color=color), background=theme.CARD, kind="cor", tip=text)
            self.dots[color].pack(side="left", padx=p(1))
        tk.Frame(row, background=theme.BORDER, width=1).pack(side="left", fill="y", padx=p(6), pady=p(4))
        for name, action, text in (("desfazer", self.undo, "Desfazer (Ctrl+Z)"), ("lixeira", self.clear, "Apagar todos os desenhos"),
                                   ("fechar", self.close, "Sair do desenho (Esc). Os desenhos somem da tela")):
            desenho.RoundButton(row, name, 32, action, background=theme.CARD, kind="liso", tip=text).pack(side="left", padx=p(1))
        self.choose()
        private(panel)
        self.follow()
        round_window(panel, p(22))

    def follow(self) -> None:
        """Fica grudada na barrinha."""
        self.panel.update_idletasks()
        width, height, gap = self.panel.winfo_reqwidth(), self.panel.winfo_reqheight(), theme.px(self.bar, 6)
        x, y = self.bar.winfo_x() + (self.bar.winfo_width() - width) // 2, self.bar.winfo_y() + self.bar.winfo_height() + gap
        screens = [screen.rect for screen in motor.monitors()]
        middle = self.bar.winfo_x() + self.bar.winfo_width() // 2, self.bar.winfo_y() + self.bar.winfo_height() // 2
        screen = next((box for box in screens if box[0] <= middle[0] < box[0] + box[2] and box[1] <= middle[1] < box[1] + box[3]), screens[0])
        if y + height > screen[1] + screen[3] - theme.px(self.bar, 44):
            y = self.bar.winfo_y() - gap - height
        self.panel.geometry(f"{min(max(x, screen[0]), screen[0] + screen[2] - width):+d}{y:+d}")
        self.panel.update_idletasks()  # erguer a janela antes disto faria o Tk esquecer o lugar novo

    def choose(self, *, tool: str = "", color: str = "") -> None:
        self.tool, self.color = tool or self.tool, color or self.color
        for name, button in self.tools.items():
            button.set(chosen=name == self.tool)
        for name, dot in self.dots.items():
            dot.set(chosen=name == self.color)

    def lift(self) -> None:
        for layer, _canvas in self.layers:
            layer.lift()
        self.panel.lift()

    def note(self, action: str, *values):
        return getattr(self.notes, action)(*values) if self.write else 0

    def part(self, event) -> tuple[float, float]:
        return min(max(event.x / self.rect[2], 0), 1), min(max(event.y / self.rect[3], 0), 1)

    def press(self, event) -> None:
        canvas = self.layers[0 if self.tool == "marca" else 1][1]
        line = max(2, round(marcas.WIDTHS[self.tool] * min(self.rect[2:])))
        x, y = event.x, event.y
        if self.tool == "quadro":
            items = [canvas.create_rectangle(x, y, x, y, outline=self.color, width=line)]
        else:
            items = [canvas.create_line(x, y, x, y + 1, fill=self.color, width=line, capstyle="round", joinstyle="round")
                     for _part in range(3 if self.tool == "seta" else 1)]
        self.active = canvas, items, [x, y], line, self.note("begin", self.tool, self.color, *self.part(event)), self.tool
        self.items.append((canvas, items, self.active[4]))

    def drag(self, event) -> None:
        if self.active is None:
            return
        canvas, items, points, line, number, tool = self.active
        x, y = min(max(event.x, 0), self.rect[2]), min(max(event.y, 0), self.rect[3])
        if tool in ("caneta", "marca"):
            points += [x, y]
            canvas.coords(items[0], *points)
        else:
            canvas.coords(items[0], *points[:2], x, y)
            if tool == "seta":
                size = min(4.5 * line, 0.6 * ((x - points[0]) ** 2 + (y - points[1]) ** 2) ** 0.5)
                for item, tip in zip(items[1:], marcas.head(*points[:2], x, y, size)):
                    canvas.coords(item, x, y, *tip)
        self.note("move", number, *self.part(event))

    def release(self, _event) -> None:
        self.active = None

    def undo(self) -> None:
        if self.items:
            canvas, items, number = self.items.pop()
            canvas.delete(*items)
            self.active = None
            self.note("erase", number)

    def clear(self) -> None:
        for canvas, items, _number in self.items:
            canvas.delete(*items)
        self.items, self.active = [], None
        self.note("clear")

    def close(self) -> None:
        if self.layers:
            self.clear()
            for window in (self.bar,):
                window.unbind("<Escape>")
                window.unbind("<Control-z>")
            self.panel.destroy()
            for layer, _canvas in self.layers:
                layer.destroy()
            self.layers = []
            self.on_close()


class Strip(tk.Canvas):
    """O vídeo inteiro numa faixa, com uma alça no começo e outra no fim."""

    def __init__(self, parent, seconds: float, changed):
        self.px = lambda value: theme.px(parent, value)
        self.wide, self.high, self.grab = self.px(334), self.px(46), self.px(12)
        super().__init__(parent, width=self.wide, height=self.high, background=theme.CARD, highlightthickness=0, takefocus=1)
        self.seconds, self.changed, self.ends, self.which = seconds, changed, [0.0, seconds], 0
        self.film = Image.new("RGB", (self.wide - 2 * self.grab, self.high), theme.INPUT)
        self.shown = self.create_image(self.grab, 0, anchor="nw")
        self.boxes = [self.create_image(0, 0, anchor="nw") for _end in (0, 1)]
        self.handles = [theme.photo(self, self.handle(side)) for side in (0, 1)]
        for box, picture in zip(self.boxes, self.handles):
            self.itemconfigure(box, image=picture)
            self.tag_bind(box, "<Enter>", lambda _event: self.configure(cursor="sb_h_double_arrow"))
            self.tag_bind(box, "<Leave>", lambda _event: self.configure(cursor=""))
        self.bind("<ButtonPress-1>", self.press)
        self.bind("<B1-Motion>", lambda event: self.move(self.which, self.moment(event.x)))
        for key, step in (("<Left>", -0.1), ("<Right>", 0.1)):
            self.bind(key, lambda _event, step=step: self.move(self.which, self.ends[self.which] + step))
        self.draw()

    def handle(self, side: int) -> Image.Image:
        k, wide, high = 4, self.grab, self.high
        image = Image.new("RGBA", (wide * k, high * k), theme.CARD)
        pen = ImageDraw.Draw(image)
        pen.rounded_rectangle((0, 0, wide * k - 1, high * k - 1), wide * k * 0.4, fill=theme.ACCENT, corners=(not side, side, side, not side))
        pen.rounded_rectangle((wide * k * 0.4, high * k * 0.32, wide * k * 0.6, high * k * 0.68), wide * k * 0.1, fill=theme.ON_ACCENT)
        return image.resize((wide, high), Image.LANCZOS)

    def moment(self, x: float) -> float:
        return (x - self.grab) / (self.wide - 2 * self.grab) * self.seconds

    def spot(self, moment: float) -> int:
        return self.grab + round(moment / self.seconds * (self.wide - 2 * self.grab))

    def press(self, event) -> None:
        self.focus_set()
        left, right = (self.spot(end) for end in self.ends)
        self.which = int(abs(event.x - right - self.grab / 2) < abs(event.x - left + self.grab / 2))
        self.move(self.which, self.moment(event.x))

    def move(self, which: int, moment: float) -> None:
        room = min(0.5, self.seconds)
        low, high = (0.0, self.ends[1] - room) if not which else (self.ends[0] + room, self.seconds)
        self.ends[which] = min(max(moment, low), high)
        self.draw()
        self.changed(which)

    def draw(self) -> None:
        left, right = (self.spot(end) for end in self.ends)
        dark = Image.blend(self.film, Image.new("RGB", self.film.size, theme.CARD), 0.75)
        dark.paste(self.film.crop((left - self.grab, 0, right - self.grab, self.high)), (left - self.grab, 0))
        pen = ImageDraw.Draw(dark)
        for y in (0, self.high - self.px(2)):
            pen.rectangle((left - self.grab, y, right - self.grab, y + self.px(2)), fill=theme.ACCENT)
        self.picture = theme.photo(self, dark.convert("RGBA"))
        self.itemconfigure(self.shown, image=self.picture)
        self.coords(self.boxes[0], left - self.grab, 0)
        self.coords(self.boxes[1], right, 0)


class Cutter:
    """Tela de cortar: imagem do ponto escolhido, faixa com as alças e o botão de salvar."""

    PARTS = 7

    def __init__(self, app, page, root, path, seconds: float, events, save):
        self.root, self.path, self.events, p = root, path, events, app.p
        self.closed, self.asked, self.want = Event(), Event(), 0.0
        page, other = app.columns(page)
        card = theme.Card(page, padx=12, pady=12)
        card.pack(fill="x", pady=(0, p(10)))
        self.size = p(334), p(188)
        self.view = tk.Label(card.body, borderwidth=0, background=theme.CARD)
        self.view.pack(pady=(0, p(10)))
        self.show(None)
        self.strip = Strip(card.body, seconds, self.changed)
        self.strip.pack()
        theme.tooltip(self.strip, "Arraste as pontas vermelhas. As setas do teclado ajustam aos poucos")
        self.text = tk.StringVar()
        tk.Label(card.body, textvariable=self.text, font=theme.BODY, background=theme.CARD, foreground=theme.TEXT).pack(pady=(p(8), 0))
        if other is not page:
            card = theme.Card(other, padx=14, pady=11)
            card.pack(fill="x", pady=(0, p(10)))
        app.save_choices(card.body)
        self.button = ttk.Button(other, text="Salvar cortado", style="Bg.Primary.TButton", command=lambda: save(*self.strip.ends))
        self.button.pack(fill="x")
        theme.autowrap(tk.Label(other, text="O vídeo inteiro continua guardado.", font=(theme.FONT, 9), background=theme.BG,
                                foreground=theme.MUTED, justify="center")).pack(fill="x", pady=(p(8), 0))
        self.view.bind("<Destroy>", lambda _event: (self.closed.set(), self.asked.set()))
        self.changed(0)
        Thread(target=self.look, daemon=True).start()

    def changed(self, which: int) -> None:
        first, last = self.strip.ends
        self.button.configure(state="disabled" if last - first > self.strip.seconds - 0.05 else "normal")
        self.text.set(f"De {tenths(first)} até {tenths(last)}. Vai ficar com {tenths(last - first)}.")
        self.want = first if not which else max(0.0, last - 0.1)
        self.asked.set()

    def look(self) -> None:
        """Busca as imagens fora da janela; só a última pedida interessa."""
        done = 0
        while not self.closed.is_set():
            if self.asked.is_set() or done >= self.PARTS:
                self.asked.wait()
                self.asked.clear()
                if not self.closed.is_set():
                    self.events.put(("quadro", (self, -1, motor.thumbnail(self.root, self.path, self.want))))
            else:
                moment = (done + 0.5) / self.PARTS * self.strip.seconds
                self.events.put(("quadro", (self, done, motor.thumbnail(self.root, self.path, moment))))
                done += 1

    def arrived(self, place: int, picture) -> None:
        if self.closed.is_set() or picture is None:
            return
        if place < 0:
            self.show(picture)
            return
        film = self.strip.film
        left, right = (round(film.width * part / self.PARTS) for part in (place, place + 1))
        scale = max((right - left) / picture.width, film.height / picture.height)
        small = picture.convert("RGB").resize((max(1, round(picture.width * scale)), max(1, round(picture.height * scale))), Image.BILINEAR)
        x, y = (small.width - right + left) // 2, (small.height - film.height) // 2
        film.paste(small.crop((x, y, x + right - left, y + film.height)), (left, 0))
        self.strip.draw()

    def show(self, picture) -> None:
        frame = Image.new("RGBA", self.size, theme.INPUT)
        if picture is not None:
            picture = picture.copy()
            picture.thumbnail(self.size, Image.LANCZOS)
            frame.paste(picture, ((frame.width - picture.width) // 2, (frame.height - picture.height) // 2))
        self.picture = theme.photo(self.view, frame)
        self.view.configure(image=self.picture)


def tenths(seconds: float) -> str:
    whole = round(seconds * 10)
    return f"{motor.clock(whole // 10)},{whole % 10}"
