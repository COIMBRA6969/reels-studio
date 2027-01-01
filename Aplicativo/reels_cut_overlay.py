"""Do "Cortar vídeo": vídeo na telinha, entrada e saída animadas e "Seguir" um ponto do vídeo."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, ttk

from PIL import Image

import reels_cut
import reels_cut_extra as extra
import reels_cut_inset as inset
import reels_cut_join as join
import reels_cut_motion as motion
import reels_cut_time as timing
import reels_stickers as stickers
import reels_theme as theme
import reels_tiles

VIDEOS = [("Vídeos", ("*.mp4", "*.mov", "*.mkv", "*.webm", "*.m4v", "*.avi")), ("Todos os arquivos", "*.*")]


class Overlays:
    # -- estado ----------------------------------------------------------------
    def start_overlays(self) -> None:
        self.insets: list[inset.Inset] = []
        self.chosen_inset, self.front = 0, "figura"  # "figura" ou "tela": quem tem as alças
        self.proxies: dict = {}
        self.inset_cache: dict = {}
        self.where_cache = None

    def clear_overlays(self) -> None:
        self.insets, self.chosen_inset, self.front, self.where_cache = [], 0, "figura", None
        self.inset_cache.clear()
        self.draw_insets()

    def apply_overlays(self, look: reels_cut.Look) -> None:
        self.insets, self.chosen_inset = list(look.insets), 0
        self.draw_insets()

    # -- telas ------------------------------------------------------------------
    def draw_inset_section(self, tab) -> None:
        px = self.studio.px
        box = self.fold(tab, "Vídeo na telinha (por cima)")
        self.press(box, "Escolher vídeo…", self.pick_inset, pady=(px(4), 0))
        self.inset_var = tk.IntVar(master=box, value=0)
        self.inset_list = self.keep(tk.Frame(box, bg=theme.BG), pady=(px(4), 0))
        panel = self.inset_panel = tk.Frame(box, bg=theme.BG)
        self.inset_size, self.inset_sound = tk.DoubleVar(master=panel, value=45), tk.BooleanVar(master=panel, value=True)
        self.inset_times = tk.StringVar(master=panel)
        self.heading(panel, "Tamanho")
        self.scale(panel, self.inset_size, 10, 100, lambda: self.set_inset(size=int(round(self.inset_size.get()))))
        self.heading(panel, variable=self.inset_times)
        self.pair(panel, ("Começa aqui", "Termina aqui"), (lambda: self.inset_here("start"), lambda: self.inset_here("end")))
        check = ttk.Checkbutton(panel, text="Com o som dele", variable=self.inset_sound, style="Bg.TCheckbutton",
                                command=lambda: self.set_inset(sound=self.inset_sound.get()))
        check.pack(anchor="w", pady=(px(6), 0))
        self.controls.append(check)
        self.press(panel, "Tirar a telinha", self.drop_inset, pady=(px(6), 0))
        self.hint(box, "Arraste a telinha no vídeo. Na prévia ela anda aos pulinhos; no vídeo salvo fica normal.")

    def draw_insets(self) -> None:
        if not hasattr(self, "inset_list"):
            return
        for child in self.inset_list.winfo_children():
            if child in self.controls:
                self.controls.remove(child)
            child.destroy()
        for index, item in enumerate(self.insets):
            name = Path(item.path).name
            radio = ttk.Radiobutton(self.inset_list, value=index, variable=self.inset_var, style="Bg.Segment.TRadiobutton",
                                    text=name if len(name) < 30 else name[:27] + "…", command=self.choose_inset)
            radio.pack(fill="x", pady=(0, self.studio.px(3)))
            self.controls.append(radio)
        if not self.insets:
            self.inset_list.configure(height=1)
            self.inset_panel.pack_forget()
            return
        self.chosen_inset = min(self.chosen_inset, len(self.insets) - 1)
        self.inset_var.set(self.chosen_inset)
        self.inset_panel.pack(fill="x", after=self.inset_list)
        self.load_inset()

    def load_inset(self) -> None:
        item = self.insets[self.chosen_inset]
        self.loading = True
        self.inset_size.set(item.size)
        self.inset_sound.set(item.sound)
        self.inset_times.set(f"Aparece de {item.start:.1f} s até {item.end:.1f} s".replace(".", ","))
        self.loading = False

    def choose_inset(self) -> None:
        self.chosen_inset, self.front = self.inset_var.get(), "tela"
        self.load_inset()
        self.seek_final(self.insets[self.chosen_inset].start + .05)

    def pick_inset(self) -> None:
        if not self.ready():
            return
        if len(self.insets) >= inset.MOST:
            self.status.set(f"Cabem {inset.MOST} telinhas. Tire uma antes.")
            return
        name = filedialog.askopenfilename(parent=self.window, title="Escolha o vídeo da telinha", filetypes=VIDEOS)
        if name:
            self.load_inset_file(Path(name))

    def load_inset_file(self, path: Path) -> None:
        if len(self.insets) >= inset.MOST:  # também chega aqui o vídeo que foi solto na janela
            self.status.set(f"Cabem {inset.MOST} telinhas. Tire uma antes.")
            return
        self.player._pause()
        root = self.studio.root
        total = round(self.final_seconds(), 2)
        start = round(self.final_time(self.player.position), 2)
        if start > total - 1:
            start = 0.0

        def work(report, progress):
            report("Preparando a telinha…")
            facts = reels_cut._facts(root, path)
            if facts["seconds"] <= .2:
                raise reels_cut.CutError("Esse vídeo não dá para usar na telinha. Escolha outro.")
            wide, high = reels_cut._size(facts["video"])
            folder = inset.make_proxy(root, str(path), lambda args: reels_cut._pipe(root, args))
            item = inset.Inset(str(path), start, round(min(total, start + facts["seconds"]), 2), wide=wide, high=high,
                               audio=bool(facts["audio"]), sound=bool(facts["audio"]))

            def done():
                self.proxies[item.path] = folder
                self.insets.append(item)
                self.chosen_inset, self.front = len(self.insets) - 1, "tela"
                self.draw_insets()
                self.change()
                self.status.set("Telinha colocada. Arraste no vídeo para mudar de lugar.")

            return done

        self.start("extra", "Preparando a telinha…", work)

    def set_inset(self, **changes) -> None:
        if self.loading or not self.ready() or not self.insets:
            return
        self.insets[self.chosen_inset] = replace(self.insets[self.chosen_inset], **changes)
        self.front = "tela"
        self.load_inset()
        self.change()

    def inset_here(self, side: str) -> None:
        if not self.ready() or not self.insets:
            return
        item, now = self.insets[self.chosen_inset], round(self.final_time(self.player.position), 2)
        if side == "start":
            self.set_inset(start=now, end=max(item.end, now + .3))
        else:
            self.set_inset(end=max(item.start + .3, now))

    def drop_inset(self) -> None:
        if self.ready() and self.insets:
            del self.insets[self.chosen_inset]
            self.chosen_inset = 0
            self.draw_insets()
            self.change()

    def proxy_of(self, item: inset.Inset) -> Path | None:
        """A pasta de quadros pequenos; refeita em segundo plano quando o trabalho é retomado."""
        folder = self.proxies.get(item.path)
        if folder is None:
            try:
                folder = self.proxies[item.path] = inset.make_proxy(
                    self.studio.root, item.path, lambda args: reels_cut._pipe(self.studio.root, args))
            except (OSError, reels_cut.CutError, RuntimeError):
                return None
        return folder

    def inset_at(self, u: float, v: float, size) -> int | None:
        moment = self.final_time(self.player.position)
        for index in range(len(self.insets) - 1, -1, -1):
            item = self.insets[index]
            left, top, wide, high = inset.box_of(item, size)
            if (inset.visible(item, moment) or index == self.chosen_inset and self.tab.get() == "figuras") \
                    and left <= u * size[0] < left + wide and top <= v * size[1] < top + high:
                return index
        return None

    # -- animação e seguir ------------------------------------------------------
    def draw_motion_box(self, panel, kind: str) -> None:
        """Entrada, saída e "Seguir" para a figurinha (kind "figura") ou o texto ("texto") escolhido."""
        px = self.studio.px
        box = tk.Frame(panel, bg=theme.BG)
        box.pack(fill="x", pady=(px(4), 0))
        made = {}
        for column, (key, title, names) in enumerate((("enter", "Entrada", motion.ENTER), ("leave", "Saída", motion.LEAVE))):
            if kind == "figura":
                names = {key_: name for key_, name in names.items() if key_ != "digitar"}
            tk.Label(box, text=title, bg=theme.BG, fg=theme.MUTED, font=theme.BODY, anchor="w").grid(row=0, column=column, sticky="w")
            combo = ttk.Combobox(box, values=list(names.values()), state="readonly", width=10)
            combo.grid(row=1, column=column, sticky="ew", padx=(0 if not column else px(4), 0))
            box.grid_columnconfigure(column, weight=1, uniform="anima")
            combo.bind("<<ComboboxSelected>>", lambda _event, key=key, combo=combo, names=names: (
                combo.selection_clear(), self.set_motion(kind, **{key: list(names)[combo.current()]})))
            self.controls.append(combo)
            made[key] = combo, names
        button = reels_tiles.Tool(box, "Seguir o que está aqui", lambda: self.toggle_follow(kind),
                                  "Ponha em cima (ou ao lado) do rosto ou do ponto, pare onde começa e clique.")
        button.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(px(4), 0))
        self.controls.append(button)
        made["follow"] = button
        setattr(self, f"motion_{kind}", made)

    def chosen_item(self, kind: str):
        items, index = (self.stickers, self.chosen_sticker) if kind == "figura" else (self.texts, self.chosen_text)
        return items[index] if 0 <= index < len(items) else None

    def load_motion(self) -> None:
        for kind in ("figura", "texto"):
            made, item = getattr(self, f"motion_{kind}", None), self.chosen_item(kind)
            if not made or item is None:
                continue
            for key in ("enter", "leave"):
                combo, names = made[key]
                combo.set(names.get(getattr(item, key, ""), "Nada"))
            made["follow"].configure(text="Parar de seguir" if getattr(item, "follow", ()) else "Seguir o que está aqui")

    def put_item(self, kind: str, item) -> None:
        if kind == "figura":
            self.stickers[self.chosen_sticker] = item
        else:
            self.texts[self.chosen_text] = item
        self.load_motion()
        self.change()

    def set_motion(self, kind: str, **changes) -> None:
        item = self.chosen_item(kind)
        if item is None or not self.ready():
            return
        if getattr(item, "kind", "") == "esconder":
            self.status.set("O “Esconder” não tem animação, para nada aparecer sem querer.")
            self.load_motion()
            return
        self.put_item(kind, motion.mark(item, **changes) if kind == "figura" else replace(item, **changes))
        item = self.chosen_item(kind)
        self.seek_final(item.start + .15 if "enter" in changes else item.end - .15)

    def toggle_follow(self, kind: str) -> None:
        item = self.chosen_item(kind)
        if item is None or not self.ready():
            return
        if item.follow if hasattr(item, "follow") else False:
            here = self.where_is(item)
            self.put_item(kind, replace(item, follow=(), x=round(here.x, 3), y=round(here.y, 3)))
            self.status.set("Parou de seguir.")
            return
        root = self.studio.root
        if self.backwards:
            self.status.set("Com um pedaço tocando ao contrário não dá para seguir. Volte ele ao normal antes.")
            return
        if motion.python_of(root) is None:
            self.fail("A parte que segue o rosto não está instalada.")
            return
        self.player._pause()
        rate, segs = self.rate(), self.segs()
        now = self.final_time(self.player.position)
        now = min(max(now, item.start), max(item.start, item.end - .3))  # onde a área foi posta
        first = timing.moment_of(segs, now, rate)
        index, local = join.locate(self.sources, first)
        source = self.sources[index]
        last = min(source.offset + source.seconds, max(first + .5, timing.moment_of(segs, item.end - 1 / rate, rate) + .1))
        # Do ponto para trás também, até o começo dele: antes dali não pode ficar parado no lugar errado.
        early = max(source.offset, first - 120, timing.moment_of(segs, item.start, rate))
        if self.look.turns or self.look.flip:
            self.fail("Para seguir, tire o Girar e o Espelhar (em Formato), siga e depois ponha de volta.")
            return
        look = replace(self.look, zoom=0)
        spot = None
        if reels_cut.framed(look) or len(self.sources) > 1 and look.ratio != "original" and source.size != self.sources[0].size:
            spot = reels_cut.placement(source.size, self.sources[0].size, look)

        def seen(x: float, y: float):  # de fração do quadro pronto para fração do quadro original
            zero = motion.output_point(0, 0, source.size, look, spot, reels_cut.layout, self.sources[0].size, False, None)
            one = motion.output_point(1, 1, source.size, look, spot, reels_cut.layout, self.sources[0].size, False, None)
            return (x - zero[0]) / (one[0] - zero[0]), (y - zero[1]) / (one[1] - zero[1])

        # A área procurada: a do "Esconder"; para o resto, um quadrado onde a pessoa pôs.
        hide = getattr(item, "kind", "") == "esconder"
        side = (item.size if hide else 16) / 100 * min(self.out_size())
        width, height = self.out_size()
        a, b = seen(item.x - side / width / 2, item.y - side / height / 2)
        c, d = seen(item.x + side / width / 2, item.y + side / height / 2)
        area = (min(1, max(0, (a + c) / 2)), min(1, max(0, (b + d) / 2)), min(.6, abs(c - a)), min(.6, abs(d - b)))
        number = self.chosen_sticker if kind == "figura" else self.chosen_text
        encoder = reels_cut._tools(root) / "ffmpeg.exe"

        def work(report, progress):
            report("Seguindo… pode levar um minuto.")
            try:
                path = motion.follow(root, encoder, source.path, source.size, local, last - source.offset, area)
                if first - early > .15:
                    report("Seguindo para trás…")
                    before = motion.follow(root, encoder, source.path, source.size, early - source.offset,
                                           local + 1 / motion.TRACK_RATE, area, backwards=True)
                    path = [point for point in before if point[0] < path[0][0] - .02] + path
            except (ValueError, OSError) as error:
                raise reels_cut.CutError(str(error)) from error
            path = tuple((round(source.offset + t, 3), x, y, lost) for t, x, y, lost in path)

            def done():
                items = self.stickers if kind == "figura" else self.texts
                if number >= len(items):
                    return
                current = items[number]
                placed_at = min(path, key=lambda point: abs(point[0] - first))
                base = motion.output_point(placed_at[1], placed_at[2], source.size, look, spot, reels_cut.layout,
                                           self.sources[0].size, False, None)
                follow = (round(current.x - base[0], 4), round(current.y - base[1], 4), path)
                items[number] = motion.mark(current, follow=follow) if kind == "figura" else replace(current, follow=follow)
                self.load_motion()
                self.change()
                lost = next((point for point in path if point[3]), None)
                if lost is None:
                    if not self.warn_follow(kind):
                        self.status.set("Pronto: agora ele acompanha. Toque o vídeo e confira.")
                    return
                at = timing.frame_of(self.segs(), lost[0], rate) / rate
                extra_word = " O “Esconder” continua cobrindo o último lugar, maior." if hide else ""
                self.status_label.configure(fg=theme.ERROR)
                self.status.set(f"Atenção: perdi o alvo perto de {int(at) // 60}:{at % 60:04.1f}.{extra_word} Confira esse trecho.")
                self.seek_final(at)

            return done

        self.start("extra", "Seguindo…", work)

    def warn_follow(self, kind: str) -> bool:
        """Avisa quando o item fica no vídeo por um tempo que o "Seguir" não acompanhou."""
        item = self.chosen_item(kind)
        if not getattr(item, "follow", ()) or not self.pieces:
            return False
        segs, rate, path = self.segs(), self.rate(), item.follow[2]
        low = timing.moment_of(segs, item.start, rate)
        high = timing.moment_of(segs, max(item.start, item.end - 1 / rate), rate)
        if low >= path[0][0] - .2 and high <= path[-1][0] + .2:
            return False
        a, b = (timing.frame_of(segs, moment, rate) / rate for moment in (path[0][0], path[-1][0]))
        self.status_label.configure(fg=theme.ERROR)
        self.status.set(f"Atenção: ele só foi seguido de {a:.1f} s a {b:.1f} s. Fora disso fica parado: "
                        "clique em Parar de seguir e siga de novo.".replace(".0 s", " s"))
        return True

    def out_size(self) -> tuple[int, int]:
        return reels_cut.layout(*self.sources[0].size, self.look)[:2]

    def where(self):
        """Onde o alvo seguido está, para a prévia (mesma conta do vídeo salvo)."""
        key = (tuple(self.kept()), self.look.speed, self.look.speeds, self.look.holds, self.look.ratio, self.look.fit,
               self.look.size, self.look.pan, self.look.area, self.look.turns, self.look.flip, self.look.zoom, self.look.zoom_points)
        if self.where_cache is None or self.where_cache[0] != key:
            self.where_cache = key, reels_cut.follow_where(self.sources, self.kept(), self.look)
        return self.where_cache[1]

    def where_is(self, item):
        """O item no lugar em que aparece agora na prévia."""
        if not getattr(item, "follow", ()) or not self.pieces:
            return item
        return motion.placed(item, self.final_time(self.player.position), self.where())

    def keep_following(self, kind: str, changes: dict) -> dict:
        """Arrastar quem está seguindo muda a distância até o alvo, sem parar de seguir."""
        item = self.chosen_item(kind)
        if not getattr(item, "follow", ()) or not {"x", "y"} & set(changes):
            return changes
        dx, dy, path = item.follow
        here = self.where_is(item)
        dx += changes.get("x", here.x) - here.x
        dy += changes.get("y", here.y) - here.y
        return dict({key: value for key, value in changes.items() if key not in ("x", "y")}, follow=(round(dx, 4), round(dy, 4), path))

    def set_sticker(self, **changes) -> None:
        if self.stickers:
            self.front = "figura"
            changes = self.keep_following("figura", changes)
        super().set_sticker(**changes)
        if {"start", "end"} & set(changes):
            self.warn_follow("figura")

    def set_text(self, **changes) -> None:
        if self.texts:
            changes = self.keep_following("texto", changes)
        super().set_text(**changes)
        if {"start", "end"} & set(changes):
            self.warn_follow("texto")

    # -- prévia -------------------------------------------------------------------
    def paint(self, image: Image.Image, moment: float, pasted: list, words: list) -> Image.Image:
        """Telinhas, figurinhas e textos do momento, na mesma ordem do vídeo salvo."""
        editing = self.tab.get() == "figuras" and not self.talk
        small = [item for index, item in enumerate(self.insets)
                 if inset.visible(item, moment) or editing and index == self.chosen_inset]
        if small:
            image = image.convert("RGB").copy()
            for item in small:
                folder = self.proxy_of(item)
                if folder is not None:
                    inset.paste(image, item, moment if inset.visible(item, moment) else item.start, folder, self.inset_cache)
        still, walking = [], []
        chosen = self.chosen_sticker if editing else -1
        for index, item in enumerate(self.stickers):
            if stickers.visible(item, moment):
                (walking if motion.moving(item) else still).append(item)
            elif index == chosen:
                still.append(self.where_is(item))
        where = self.where() if any(getattr(item, "follow", ()) for item in (*self.stickers, *self.texts)) else None
        for item in walking:
            if item.kind == "esconder":
                there = motion.placed(item, moment, where)
                image = stickers.put(image, [replace(there, start=0.0, end=1e9)])
        if still:
            image = stickers.put(image, [replace(item, start=0.0, end=1e9) for item in still])
        image = extra.written(image, [item for item in words if not motion.moving(item)])
        for item in [*(item for item in walking if item.kind != "esconder"), *words]:
            if not motion.moving(item):
                continue
            # parado no meio do tempo quando a pessoa está arrumando um que ainda não apareceu
            at = moment if item.start <= moment < item.end else (item.start + item.end) / 2
            over = motion.layer(item, image.size, at, where)
            image = image.convert("RGB").copy()
            image.paste(over, (0, 0), over)
        return image
