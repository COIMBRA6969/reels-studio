"""Do "Cortar vídeo": movimento de câmera ("Começa assim / Termina assim"), efeitos de imagem e tocar ao contrário.

Movimento e efeitos são filtros do FFmpeg no quadro já enquadrado, antes de textos e figurinhas. Parado, a prévia
passa o quadro pelos mesmos filtros; tocando, só o movimento aparece.
"""
from __future__ import annotations

import subprocess
from pathlib import Path
import tkinter as tk

from PIL import Image

import reels_cut_extra as extra
import reels_cut_time as timing
import reels_theme as theme
import reels_tiles

EFFECTS = {"granulado": "Granulado", "vhs": "Fita antiga", "tremida": "Tremida", "sonho": "Brilho sonhador",
           "falha": "Falha digital"}
WHOLE = 1e9
BACKWARDS_MOST = 20.0  # segundos por pedaço ao contrário
CHUNK = 0.5  # o FFmpeg inverte um trecho por vez: só ele fica na memória


# ---------------------------------------------------------------- filtros
def ranges(look, segs, rate: int, total: int):
    """(movimentos [(f0, f1, começo, fim)], efeitos {nome: [(f0, f1)]}) em quadros do vídeo pronto."""
    def frames(a: float, b: float) -> tuple[int, int]:
        if b >= WHOLE:
            return 0, total
        return timing.frame_of(segs, a, rate), timing.frame_of(segs, b - .5 / rate, rate) + 1

    moves = [(*frames(a, b), first, last) for a, b, first, last in look.moves]
    effects: dict = {}
    for a, b, name in look.imagefx:
        effects.setdefault(name, []).append(frames(a, b))
    return [move for move in moves if move[1] - move[0] > 1], {name: [r for r in found if r[1] > r[0]]
                                                             for name, found in effects.items()}


def window_at(move, number: float) -> tuple[float, float, float]:
    """(esquerda, topo, largura) da parte do quadro mostrada no quadro ``number`` de um movimento."""
    first, last, (z0, x0, y0), (z1, x1, y1) = move
    part = min(1.0, max(0.0, (number - first) / max(1, last - 1 - first)))
    eased = part * part * (3 - 2 * part)  # começa e termina devagar
    zoom, x, y = (a + (b - a) * eased for a, b in ((z0, z1), (x0, x1), (y0, y1)))
    wide = 1 / max(1.0, zoom)
    return min(1 - wide, max(0.0, x - wide / 2)), min(1 - wide, max(0.0, y - wide / 2)), wide


def shake(number: int) -> tuple[float, float]:
    import math
    return .012 * math.sin(number * 2.1), .012 * math.cos(number * 1.7)


def _camera(moves, shaking, start: int) -> str:
    """Um só filtro para o movimento e a tremida. ``start``: quadro do vídeo inteiro em que este arquivo começa."""
    n = f"(on-1+{start})"
    left, top, wide = [], [], []
    for first, last, (z0, x0, y0), (z1, x1, y1) in moves:
        inside = f"between({n},{first},{last - 1})"
        part = f"clip(({n}-{first})/{max(1, last - 1 - first)},0,1)"
        eased = f"({part})*({part})*(3-2*({part}))"
        size = f"(1/max(1,{z0}+({z1 - z0:.5f})*{eased}))"
        wide.append(f"{inside}*(1-{size})")
        left.append(f"{inside}*clip({x0}+({x1 - x0:.5f})*{eased}-{size}/2,0,1-{size})")
        top.append(f"{inside}*clip({y0}+({y1 - y0:.5f})*{eased}-{size}/2,0,1-{size})")
    if shaking:
        on = "gt(" + "+".join(f"between({n},{a},{b - 1})" for a, b in shaking) + ",0)"
        wide.append(f"{on}*0.03")  # folga para o quadro balançar sem mostrar a borda
        left.append(f"{on}*(0.015+0.012*sin({n}*2.1))")
        top.append(f"{on}*(0.015+0.012*cos({n}*1.7))")
    L, T, S = "+".join(left) or "0", "+".join(top) or "0", "1-(" + ("+".join(wide) or "0") + ")"
    x0, x1, y0, y1 = f"W*({L})", f"W*(({L})+({S}))", f"H*({T})", f"H*(({T})+({S}))"
    return (f"perspective=x0='{x0}':y0='{y0}':x1='{x1}':y1='{y0}':x2='{x0}':y2='{y1}':x3='{x1}':y3='{y1}'"
            ":sense=source:eval=frame:interpolation=linear")


def filters(look, segs, rate: int, total: int, size: tuple[int, int], start: int = 0, always: str = "") -> list[str]:
    """Filtros de movimento e efeitos. ``always``: um efeito aplicado em tudo (prévia parada)."""
    moves, effects = ranges(look, segs, rate, total) if not always else ([], {always: [(0, 10 ** 7)]})
    made = []
    shaking = effects.get("tremida", [])
    if moves or shaking:
        made.append(_camera(moves, shaking, start))
    wide, tall = size

    def on(found) -> str:
        return "enable='" + "+".join(f"between(n+{start},{a},{b - 1})" for a, b in found) + "'"

    if effects.get("sonho"):
        when = on(effects["sonho"])
        sigma = max(2.0, min(size) / 90)
        made.append(f"split[sharp][soft];[soft]gblur=sigma={sigma:.1f}[glow];[sharp][glow]blend=c0_mode=screen:c0_opacity=0.45:"
                    f"c1_mode=normal:c2_mode=normal:{when}")
    if effects.get("vhs"):
        when = on(effects["vhs"])
        shift = max(2, round(wide / 160))
        made += [f"chromashift=cbh={shift}:crh=-{shift}:{when}", f"eq=saturation=1.25:contrast=0.9:brightness=0.02:{when}",
                 f"gblur=sigma=0.8:steps=1:{when}", f"noise=c0s=18:c0f=t:{when}",
                 f"drawgrid=w=iw:h={max(3, tall // 240)}:t=1:c=black@0.18:{when}"]
    if effects.get("granulado"):
        made.append(f"noise=c0s=30:c0f=t+u:{on(effects['granulado'])}")
    if effects.get("falha"):
        # Um tranco curto por segundo (bem abaixo de 3 por segundo, sem clarões).
        burst = "enable='(" + "+".join(f"between(n+{start},{a},{b - 1})" for a, b in effects["falha"]) + \
                f")*lt(mod(n+{start},{rate}),{max(2, rate // 8)})'"
        shift = max(4, round(wide / 60))
        made += [f"chromashift=cbh={shift}:crv={shift // 2}:crh=-{shift}:{burst}", f"noise=c0s=30:c0f=t:{burst}"]
    return made


def on_still(encoder: Path, image: Image.Image, names, out: tuple[int, int]) -> Image.Image:
    """A prévia parada: o quadro passa pelos mesmos filtros do vídeo salvo, no tamanho dele."""
    shown = image.size
    image = image.convert("RGB").resize(out, Image.Resampling.BICUBIC)
    wide, tall = out

    class Look:
        moves, imagefx = (), ()

    chain = ["format=yuv420p"]
    for name in names:
        chain += filters(Look, [], 30, 1, (wide, tall), 0 if name != "falha" else 1, always=name)
    process = extra.start([encoder, "-v", "error", "-nostdin", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{wide}x{tall}", "-i", "-",
                           "-vf", ",".join([*chain, "format=rgb24"]), "-frames:v", "1", "-f", "rawvideo", "-"],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        data = process.communicate(image.tobytes(), timeout=15)[0]
    except subprocess.TimeoutExpired:
        process.kill()
        return image.resize(shown, Image.Resampling.BOX)
    if len(data) == wide * tall * 3:
        image = Image.frombytes("RGB", (wide, tall), data)
    return image.resize(shown, Image.Resampling.BOX)


def reversed_copy(encoder: Path, video: Path, start: float, length: float, colour: str, sound: bool, folder: Path,
                  tag: str, rate: int, run) -> Path:
    """O trecho [start, start+length] ao contrário, num arquivo provisório. ``run(args)`` roda o FFmpeg em ``folder``."""
    parts = []
    count = max(1, int(length / CHUNK + .999))
    for index in range(count):
        begin = start + index * CHUNK
        span = min(CHUNK, start + length - begin)
        frames = max(1, round(span * rate))
        part = folder / f"volta{tag}_{index}.mkv"
        audio = (["-map", "0:a:0", "-af", f"aresample=48000:async=1:first_pts=0,apad,atrim=end={frames / rate:.6f},areverse",
                  "-c:a", "pcm_s16le", "-ac", "2"] if sound else [])
        run(["-y", "-ss", f"{begin:.6f}", "-t", f"{span + .5:.6f}", "-i", video, "-map", "0:V:0", "-vf",
             f"{colour},fps={rate}:start_time=0,tpad=stop_mode=clone:stop_duration=1,trim=end_frame={frames},"
             "crop=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p,reverse,setpts=N/FRAME_RATE/TB",
             *audio, "-c:v", "libx264", "-preset", "ultrafast", "-crf", "12", "-color_range", "tv", "-colorspace", "bt709",
             "-color_primaries", "bt709", "-color_trc", "bt709", part])
        parts.append(part)
    listing = folder / f"volta{tag}.txt"
    listing.write_text("".join(f"file {part.name}\n" for part in reversed(parts)), encoding="ascii")
    made = folder / f"volta{tag}.mkv"
    run(["-y", "-f", "concat", "-safe", "0", "-i", listing.name, "-c", "copy", made.name])
    for part in parts:
        part.unlink(missing_ok=True)
    return made


# ---------------------------------------------------------------- tela
class Art:
    def start_art(self) -> None:
        self.moves, self.imagefx, self.backwards = (), (), ()

    def clear_art(self) -> None:
        self.start_art()
        self.draw_art()

    def apply_art(self, look) -> None:
        self.moves, self.imagefx, self.backwards = look.moves, look.imagefx, look.backwards
        self.draw_art()

    def art_piece(self) -> tuple[float, float] | None:
        if not self.ready():
            return None
        start, end, keep = self.pieces[self.chosen]
        if not keep:
            self.status.set("Esse pedaço está removido. Traga de volta antes.")
            return None
        return start, end

    def draw_move_section(self, tab) -> None:
        box = self.fold(tab, "Mover a câmera no pedaço")
        self.pair(box, ("Começa assim", "Termina assim"), (lambda: self.set_move(0), lambda: self.set_move(1)),
                  pady=(self.studio.px(4), 0))
        self.press(box, "Sem movimento neste pedaço", self.drop_move, style="Bg.Ghost.TButton", pady=(self.studio.px(4), 0))
        self.hint(box, "Aproxime o vídeo com a roda do mouse e arraste até ficar como quer começar; clique em “Começa assim”. "
                       "Faça o mesmo para o fim.")

    def draw_imagefx_section(self, tab) -> None:
        self.heading(tab, "Efeitos de imagem")
        self.imagefx_where = tk.StringVar(master=tab, value="tudo")
        self.imagefx_var = tk.StringVar(master=tab, value="")
        self.effect_list = self.keep(reels_tiles.Gallery(tab, [("Nenhum", ""), *((name, key) for key, name in EFFECTS.items())], self.imagefx_var,
                                                         self.set_imagefx, self.small_effect))
        self.heading(tab, "Onde aparece")
        self.choices(tab, self.imagefx_where, [("No vídeo todo", "tudo"), ("Só no pedaço", "pedaco")], self.draw_art, 2)
        self.hint(tab, "Com o vídeo tocando, o efeito só aparece no vídeo salvo.")

    def small_effect(self, name, image):
        return on_still(self.player.encoder, image, [name], image.size) if name else image

    def draw_backwards_section(self, box) -> None:
        self.pair(box, ("Ao contrário", "Do jeito normal"), (lambda: self.set_backwards(True), lambda: self.set_backwards(False)),
                  pady=(self.studio.px(4), 0))
        self.hint(box, "Ao contrário: até 20 segundos por pedaço. Aparece só no vídeo salvo.")

    def _range(self) -> tuple[float, float] | None:
        if self.imagefx_where.get() == "tudo":
            return 0.0, WHOLE
        return self.art_piece()

    def draw_art(self) -> None:
        if not hasattr(self, "imagefx_var"):
            return
        if self.imagefx_where.get() == "tudo" or not self.pieces or self.chosen >= len(self.pieces):
            a, b = 0.0, WHOLE
        else:
            a, b, _ = self.pieces[self.chosen]
        self.imagefx_var.set(next((name for first, last, name in self.imagefx if abs(first - a) < .01 and abs(last - b) < .01), ""))

    def set_imagefx(self) -> None:
        found = self._range() if self.ready() else None
        if found is None:
            return
        a, b = found
        name = self.imagefx_var.get()
        # "No vídeo todo" troca tudo; no pedaço, troca só o que encosta nele.
        rest = () if b >= WHOLE else tuple(item for item in self.imagefx if item[1] <= a + .01 or item[0] >= b - .01)
        found = rest + (((a, b, name),) if name else ())
        if found == self.imagefx:
            return
        self.remember()
        self.imagefx = found
        self.change()
        self.player.redraw()

    def set_move(self, which: int) -> None:
        found = self.art_piece()
        if found is None:
            return
        a, b = found
        left, top, near = self.view_box()
        wide = 1 / near
        # O que está na tela já pode estar movido: a vista é levada de volta para o quadro inteiro.
        segs, rate = self.segs(), self.rate()
        number = round(self.final_time(self.player.position) * rate)
        for move in ranges(self.look, segs, rate, timing.total(segs))[0]:
            if move[0] <= number < move[1]:
                x, y, part = window_at(move, number)
                left, top, wide = x + left * part, y + top * part, wide * part
        here = (round(1 / wide, 3), round(left + wide / 2, 4), round(top + wide / 2, 4))
        old = next((item for item in self.moves if abs(item[0] - a) < .01 and abs(item[1] - b) < .01), None)
        pair = [old[2], old[3]] if old else [(1.0, .5, .5), (1.0, .5, .5)]
        pair[which] = here
        rest = tuple(item for item in self.moves if item[1] <= a + .01 or item[0] >= b - .01)
        self.remember()
        self.moves = rest + ((a, b, pair[0], pair[1]),)
        self.closer(0)  # a vista volta: o movimento passa a ser do vídeo
        self.change()
        self.seek_final(self._final_of(a if not which else b - .1))
        self.status.set(("Começo" if not which else "Fim") + " do movimento guardado. " +
                        ("Agora enquadre como quer terminar." if not which else "Toque o vídeo para ver."))

    def _final_of(self, moment: float) -> float:
        return timing.frame_of(self.segs(), moment, self.rate()) / self.rate()

    def drop_move(self) -> None:
        found = self.art_piece()
        if found is None:
            return
        a, b = found
        rest = tuple(item for item in self.moves if item[1] <= a + .01 or item[0] >= b - .01)
        if rest == self.moves:
            return
        self.remember()
        self.moves = rest
        self.change()
        self.player.redraw()

    def set_backwards(self, on: bool) -> None:
        found = self.art_piece()
        if found is None:
            return
        a, b = found
        rest = tuple(item for item in self.backwards if item[1] <= a + .01 or item[0] >= b - .01)
        if on:
            if b - a > BACKWARDS_MOST + .05:
                self.status.set("Ao contrário vale para até 20 segundos. Use Dividir para separar um pedaço menor.")
                return
            if any(a - .01 <= moment < b for moment, _ in self.holds):
                self.status.set("Descongele o momento desse pedaço antes.")
                return
            if any(getattr(item, "follow", ()) for item in (*self.stickers, *self.texts)):
                self.status.set("Pare de seguir antes de tocar ao contrário (para o “Esconder” não ficar no lugar errado).")
                return
            if len(rest) >= 6:
                self.status.set("Dá para inverter no máximo 6 pedaços.")
                return
            rest += ((a, b),)
        if tuple(sorted(rest)) == self.backwards:
            return
        self.remember()
        self.backwards = tuple(sorted(rest))
        self.change()
        self.draw()
        self.status.set("Esse pedaço vai tocar ao contrário no vídeo salvo." if on else "Pedaço do jeito normal.")

    # -- letras -------------------------------------------------------------
    def pick_font(self, where: str) -> None:
        if not self.ready():
            return
        from reels_font_window import FontWindow
        import reels_photo_edit as engine

        item = self.texts[self.chosen_text] if where == "texto" and self.texts else None
        variable = self.font_var if where == "texto" else self.caption_font
        sample = item.content if item else (self.phrases[0].text if self.phrases else "Sua legenda aqui")
        self.font_window = FontWindow(self.studio.window, self.studio.root, variable.get(), sample,
                                      lambda name: self.use_font(where, name),
                                      {name: engine.font_file(name) for name in engine.FONTS})

    def use_font(self, where: str, name: str) -> None:
        if not self.ready():
            return
        if where == "texto":
            self.font_var.set(name)
            self.set_text(font=name)
        else:
            self.caption_font.set(name)
            self.set_caption_style()
        self.player.redraw()

    # -- prévia -------------------------------------------------------------
    def shown_caption(self) -> str:
        if self.pieces and self.talk is None and any(a <= self.player.position < b for a, b in self.backwards):
            return ""  # fala ao contrário não leva legenda
        return super().shown_caption()

    def art_on_preview(self, image: Image.Image, moment: float) -> Image.Image:
        if not (self.moves or self.imagefx) or not self.pieces:
            return image
        segs, rate = self.segs(), self.rate()
        total = timing.total(segs)
        number = min(total - 1, max(0, round(moment * rate)))
        moves, effects = ranges(self.look, segs, rate, total)
        for move in moves:
            if move[0] <= number < move[1]:
                left, top, wide = window_at(move, number)
                image = image.resize(image.size, Image.Resampling.BILINEAR, box=(
                    left * image.width, top * image.height, (left + wide) * image.width, (top + wide) * image.height))
        names = [name for name, found in effects.items() if any(a <= number < b for a, b in found)]
        if names and not self.player.playing and self.talk is None:
            import reels_cut
            image = on_still(reels_cut._tools(self.studio.root) / "ffmpeg.exe", image, names, self.out_size())
        return image
