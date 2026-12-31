"""Do "Cortar vídeo": a tela de cobrir palavrões. Quem acha as palavras e tapa o som é o reels_censor."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from threading import Event, Thread
import tempfile
import tkinter as tk
from tkinter import ttk
import wave

import reels_censor as engine
import reels_prefs as prefs
import reels_sheet
import reels_theme as theme

SOUNDS = {"bip": "Bip", "silencio": "Silêncio", "abafado": "Som abafado"}


def my_words(root, key: str) -> list[str]:
    """``key``: "palavroes_mais" (marcar também) ou "palavroes_menos" (nunca marcar)."""
    return [item for item in str(prefs.read_all(root).get(key, "")).split("|") if item]


def put_word(root, word: str, key: str | None) -> None:
    """Põe a palavra numa das duas listas (e tira da outra); ``key`` None tira das duas."""
    word = " ".join(word.replace("|", " ").split()).casefold()
    if not word:
        return
    data = prefs.read_all(root)
    for name in ("palavroes_mais", "palavroes_menos"):
        items = [item for item in my_words(root, name) if item != word]
        data[name] = "|".join([*items, word] if name == key else items)
    prefs.write_all(root, data)


# ---------------------------------------------------------------- vídeo salvo
def segment_filter(ranges, mode: str, first: float, length: float, level, tag: str, mirrored: bool = False) -> str:
    """Filtro do som de um pedaço que começa em ``first`` (tempo original) e dura ``length``; "" se nada a cobrir."""
    local = [(a - first, b - first) for a, b, *_ in ranges if b > first and a < first + length]
    if mirrored:
        local = [(length - b, length - a) for a, b in local]
    return engine.audio_filter(local, mode, 48000, length, level, tag) + "," if local else ""


def levels(encoder: Path, sounds, sources, ranges) -> list:
    """Volume da fala perto das palavras cobertas, para o bip de cada vídeo."""
    result = []
    for sound, source in zip(sounds, sources):
        local = [(a - source.offset, b - source.offset) for a, b, *_ in ranges
                 if b > source.offset and a < source.offset + source.seconds]
        result.append(engine.measure(sound, local, encoder) if local and source.facts["audio"] else None)
    return result


def masked(phrases, ranges) -> list:
    """As frases da legenda com as palavras cobertas viram "p**a"."""
    result = []
    for phrase in phrases:
        hidden = [item[2] for item in ranges if item[2] and item[0] < phrase.end and item[1] > phrase.start]
        if not hidden:
            result.append(phrase)
            continue
        text = engine.mask(phrase.text, hidden)
        words, new = phrase.words, text.split()
        if words and len(new) == len(words):
            words = tuple((a, b, shown) for (a, b, _), shown in zip(words, new))
        elif words:
            words = tuple((a, b, engine.mask(w, hidden)) for a, b, w in words)
        result.append(replace(phrase, text=text, words=words))
    return result


def cover_wav(source: Path, target: Path, ranges, mode: str, level) -> None:
    """O som da prévia coberto, lido em blocos de 30 s (um vídeo de 1 hora não enche a memória)."""
    with wave.open(str(source), "rb") as sound, wave.open(str(target), "wb") as out, \
            tempfile.TemporaryDirectory(prefix="previa_") as folder:
        out.setparams(sound.getparams())
        rate, total, at = sound.getframerate(), sound.getnframes(), 0
        piece, done = Path(folder) / "a.wav", Path(folder) / "b.wav"
        while at < total:
            end = at + rate * 30
            for a, b, *_ in sorted(ranges):
                if a * rate - rate / 10 < end < b * rate + rate / 10:
                    end = int(b * rate + rate / 5)  # o bloco não acaba no meio de uma palavra
            data = sound.readframes(end - at)
            local = [(a - at / rate, b - at / rate) for a, b, *_ in ranges if at <= a * rate < end]
            if local:
                with wave.open(str(piece), "wb") as part:
                    part.setparams(sound.getparams())
                    part.writeframes(data)
                engine.apply_wav(piece, done, local, mode, level)
                with wave.open(str(done), "rb") as part:
                    data = part.readframes(part.getnframes())
            out.writeframes(data)
            at = end


# ---------------------------------------------------------------- tela
class Censor:
    def start_censor(self) -> None:
        self.censor, self.censor_sound, self.censor_mask = (), "bip", True
        self.censor_found: list = []  # [(começo, fim, palavra, certo, frase)]
        self.censor_window, self.heard_key = None, None

    def clear_censor(self) -> None:
        if self.censor_window is not None and self.censor_window.alive():
            self.censor_window.close()
        self.start_censor()

    def apply_censor(self, look) -> None:
        self.censor, self.censor_sound, self.censor_mask = look.censor, look.censor_sound, look.censor_mask
        self.censor_found = [(a, b, word, True, "") for a, b, word in look.censor]

    def censor_fields(self) -> dict:
        return {"censor": self.censor, "censor_sound": self.censor_sound, "censor_mask": self.censor_mask}

    def open_censor(self) -> None:
        if not self.ready():
            return
        if self.censor_window is not None and self.censor_window.alive():
            self.censor_window.window.lift()
            return
        self.player._pause()
        self.censor_window = CensorWindow(self)

    def shown_caption(self) -> str:
        text = super().shown_caption()
        if text and self.censor and self.censor_mask:
            at = self.player.position
            phrase = next((p for p in self.phrases if p.start <= at < p.end), None)
            if phrase is not None:
                hidden = [w for a, b, w in self.censor if w and a < phrase.end and b > phrase.start]
                text = engine.mask(text, hidden)
        return text

    def sync_censor(self) -> None:
        """A prévia toca o mesmo som coberto do vídeo salvo."""
        player = self.player
        if player is None or not player.audio_ready or player.audio is None:
            return
        ranges = tuple((a, b) for a, b, _ in self.censor)
        key = (str(player.folder), ranges, self.censor_sound)
        if key == self.heard_key or (not ranges and (self.heard_key is None or self.heard_key[0] != key[0])):
            return
        self.heard_key = key
        import reels_cut
        import reels_preview

        source = player.folder / "audio.wav"
        try:
            if ranges:
                target = player.folder / f"coberto{abs(hash(key))}.wav"
                level = engine.measure(source, ranges, reels_cut._tools(self.studio.root) / "ffmpeg.exe")
                cover_wav(source, target, ranges, self.censor_sound, level)
                source = target
            player._pause()
            player.audio.close()
            player.audio = reels_preview._WaveAudio(source)
        except (OSError, wave.Error, RuntimeError, ValueError):
            self.status.set("Não consegui preparar o som da prévia. No vídeo salvo as palavras saem cobertas.")


class CensorWindow:
    def __init__(self, page):
        self.page, studio = page, page.studio
        px = self.px = studio.px
        window = self.window = reels_sheet.Sheet(studio.window)
        theme.window(window, "Cobrir palavrões")
        window.geometry(f"{px(540)}x{min(px(640), window.winfo_screenheight() - 90)}")
        window.transient(studio.window.winfo_toplevel())
        window.protocol("WM_DELETE_WINDOW", self.close)
        self.cancel, self.busy, self.answer, self.progress = Event(), False, None, 0.0
        top = tk.Frame(window, bg=theme.BG)
        top.pack(fill="x", padx=px(14), pady=(px(12), 0))
        self.search_button = studio.button(top, "Procurar palavrões", self.search, style="Bg.Primary.TButton")
        self.search_button.pack(side="left")
        studio.button(top, "Minha lista de palavras…", self.words_window, style="Bg.TButton").pack(side="right")
        self.message = tk.StringVar(master=window, value="Clique em Procurar, ou marque um momento à mão.")
        studio.flow(window, variable=self.message, color=theme.TEXT, bg=theme.BG).pack(fill="x", padx=px(14), pady=px(6))

        foot = tk.Frame(window, bg=theme.BG)
        foot.pack(side="bottom", fill="x", padx=px(14), pady=px(12))
        studio.button(foot, "Aplicar", self.apply, style="Bg.Primary.TButton").pack(side="right")
        studio.button(foot, "Tirar tudo", self.drop, style="Bg.TButton").pack(side="right", padx=px(8))
        self.mask = tk.BooleanVar(master=window, value=page.censor_mask)
        ttk.Checkbutton(window, text="Esconder na legenda (p**a)", variable=self.mask).pack(side="bottom", anchor="w",
                                                                                         padx=px(14))
        options = tk.Frame(window, bg=theme.BG)
        options.pack(side="bottom", fill="x", padx=px(14), pady=px(6))
        studio.label(options, "No som:", bg=theme.BG).pack(side="left")
        self.sound = tk.StringVar(master=window, value=page.censor_sound)
        for key, name in SOUNDS.items():
            ttk.Radiobutton(options, text=name, value=key, variable=self.sound).pack(side="left", padx=px(6))
        hand = tk.Frame(window, bg=theme.BG)
        hand.pack(side="bottom", fill="x", padx=px(14), pady=(px(6), 0))
        studio.button(hand, "Marcar onde a agulha está", self.mark, style="Bg.TButton").pack(side="left")
        self.length = tk.StringVar(master=window, value="0,5")
        ttk.Combobox(hand, textvariable=self.length, width=4, state="readonly",
                     values=("0,3", "0,5", "1", "2", "3", "5")).pack(side="left", padx=px(6))
        studio.label(hand, "segundos", bg=theme.BG).pack(side="left")

        holder = tk.Frame(window, bg=theme.BG)
        holder.pack(fill="both", expand=True, padx=px(14))
        canvas = tk.Canvas(holder, bg=theme.BG, highlightthickness=0)
        bar = ttk.Scrollbar(holder, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        self.rows = tk.Frame(canvas, bg=theme.BG)
        inside = canvas.create_window(0, 0, window=self.rows, anchor="nw")
        self.rows.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(inside, width=event.width))
        window.bind("<MouseWheel>", lambda event: canvas.yview_scroll(-1 if event.delta > 0 else 1, "units"))
        on = {(a, b) for a, b, _ in page.censor}
        self.items = [[item, tk.BooleanVar(master=window, value=(item[0], item[1]) in on)] for item in page.censor_found]
        theme.dark_title(window, True)
        self.draw()

    def alive(self) -> bool:
        return bool(self.window.winfo_exists())

    def close(self) -> None:
        self.cancel.set()
        self.window.destroy()

    def draw(self) -> None:
        for child in self.rows.winfo_children():
            child.destroy()
        for (start, _end, word, sure, around), var in self.items:
            row = tk.Frame(self.rows, bg=theme.BG)
            row.pack(fill="x", pady=self.px(2))
            ttk.Button(row, text="Ver", width=4, command=lambda at=start: self.show(at)).pack(side="right")
            text = f"{int(start // 60)}:{int(start % 60):02d}   {word or 'momento marcado'}"
            ttk.Checkbutton(row, text=text + ("" if sure else "   (pode não ser palavrão)"), variable=var).pack(anchor="w")
            if around:
                self.page.studio.flow(row, f"“{around}”", bg=theme.BG).pack(fill="x", padx=(self.px(24), 0))

    def show(self, at: float) -> None:
        if self.page.ready():
            self.page.player._pause()
            self.page.player._seek(max(0.0, at - 0.3))

    def mark(self) -> None:
        if not self.page.ready():
            return
        start = round(self.page.player.position, 3)
        length = float(self.length.get().replace(",", "."))
        item = (start, round(min(self.page.duration, start + length), 3), "", True, "")
        self.items.append([item, tk.BooleanVar(master=self.window, value=True)])
        self.items.sort(key=lambda entry: entry[0][0])
        self.draw()
        self.message.set("Momento marcado. Clique em Aplicar.")

    def search(self) -> None:
        page = self.page
        if self.busy:
            self.cancel.set()
            return
        if not page.ready():
            return
        self.busy, cancel, self.answer, self.progress = True, Event(), None, 0.0
        self.cancel = cancel
        self.search_button.configure(text="Parar")
        self.message.set("Ouvindo o vídeo… Pode levar alguns minutos.")
        root, source, pieces, more = page.studio.root, page.source, page.kept(), page.look.more
        seconds, known = page.duration, None
        if page.phrases and not page.unheard() and all(p.words for p in page.phrases):
            known = [word for p in page.phrases for word in p.words]

        def work() -> None:
            import reels_cut
            import reels_cut_speech as speech

            try:
                words = known
                if words is None:
                    found = speech.phrases(root, source, pieces, more,
                                           lambda done: setattr(self, "progress", done), cancel)
                    words = [word for p in found for word in p.words]
                words = sorted(words)
                result = []
                hits = engine.find(words, my_words(root, "palavroes_mais"), my_words(root, "palavroes_menos"))
                for hit in hits:
                    for start, end in engine.widen([hit], words, seconds):
                        around = " ".join(w[2] for w in words if hit.start - 2 < w[0] < hit.end + 2)
                        result.append((start, end, hit.text.strip(" .,!?…"), hit.sure, around))
                self.answer = ("ok", result)
            except speech.Cancelled:
                self.answer = ("stop", None)
            except Exception as error:
                self.answer = ("erro", str(error) if isinstance(error, reels_cut.CutError) else
                               "Não consegui ouvir o vídeo. Marque os momentos à mão.")

        Thread(target=work, daemon=True).start()
        self.wait()

    def wait(self) -> None:
        if not self.alive():
            return
        if self.answer is None:
            if self.progress:
                self.message.set(f"Ouvindo o vídeo… {int(self.progress * 100)}%")
            self.window.after(200, self.wait)
            return
        kind, value = self.answer
        self.busy = False
        self.search_button.configure(text="Procurar palavrões")
        if kind == "erro":
            self.message.set(value)
        elif kind == "stop":
            self.message.set("Parei. Nada mudou.")
        else:
            by_hand = [entry for entry in self.items if not entry[0][2]]
            self.items = sorted(by_hand + [[item, tk.BooleanVar(master=self.window, value=item[3])] for item in value],
                                key=lambda entry: entry[0][0])
            self.draw()
            self.message.set(f"Achei {len(value)}. Confira as marcadas e clique em Aplicar." if value else
                             "Não achei palavrão. Se precisar, marque o momento à mão.")

    def apply(self) -> None:
        page = self.page
        if not page.ready():
            self.message.set("Espere o vídeo ficar pronto para aplicar.")
            return
        chosen = tuple((item[0], item[1], item[2]) for item, var in self.items if var.get())
        now = (chosen, self.sound.get(), self.mask.get())
        page.censor_found = [item for item, _ in self.items]
        if now != (page.censor, page.censor_sound, page.censor_mask):
            page.remember()
            page.censor, page.censor_sound, page.censor_mask = now
            page.change()
            page.sync()
        count = len(chosen)
        self.message.set("Nada coberto." if not count else
                         f"Pronto: {count} {'trecho coberto' if count == 1 else 'trechos cobertos'}. Ouça na prévia e salve.")

    def drop(self) -> None:
        for _, var in self.items:
            var.set(False)
        self.apply()

    def words_window(self) -> None:
        root, px = self.page.studio.root, self.px
        window = reels_sheet.Sheet(self.window)
        theme.window(window, "Minha lista de palavras")
        window.transient(self.window)
        entry = ttk.Entry(window, font=theme.BODY, width=36)
        entry.pack(fill="x", padx=px(12), pady=(px(12), px(4)))
        box = tk.Listbox(window, height=12, bg=theme.INPUT, fg=theme.TEXT, highlightthickness=0, font=theme.BODY)
        shown: list = []

        def fill() -> None:
            box.delete(0, "end")
            shown.clear()
            for key, label in (("palavroes_mais", "cobrir"), ("palavroes_menos", "nunca cobrir")):
                for word in my_words(root, key):
                    shown.append(word)
                    box.insert("end", f"{word}   — {label}")

        def put(key: str) -> None:
            put_word(root, entry.get(), key)
            entry.delete(0, "end")
            fill()

        def drop() -> None:
            for index in box.curselection():
                put_word(root, shown[index], None)
            fill()

        for text, key in (("Cobrir esta palavra também", "palavroes_mais"), ("Nunca cobrir esta palavra", "palavroes_menos")):
            self.page.studio.button(window, text, lambda key=key: put(key), style="Bg.TButton").pack(fill="x", padx=px(12),
                                                                                                  pady=(px(2), 0))
        box.pack(fill="both", expand=True, padx=px(12), pady=px(8))
        self.page.studio.button(window, "Tirar da lista a marcada", drop, style="Bg.TButton").pack(padx=px(12),
                                                                                                pady=(0, px(12)))
        self.page.studio.flow(window, "Os palavrões comuns já vêm na lista. Depois, clique em Procurar de novo.",
                              bg=theme.BG).pack(fill="x", padx=px(12), pady=(0, px(10)))
        fill()
