"""Janela da legenda do post: o app vê o vídeo, sugere o texto com hashtags e a pessoa muda o que quiser."""
from __future__ import annotations

from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Event, Thread
import tkinter as tk
from tkinter import ttk

import reels_post_text as engine
import reels_sheet
import reels_theme as theme

LIMIT = 2200  # o Instagram corta acima disso


def show(studio, file) -> "PostWindow | None":
    if file is None or not Path(file).is_file():
        studio.show_status("O arquivo não está mais no lugar. Atualize a lista.", error=True)
        return None
    return PostWindow(studio, Path(file))


class PostWindow:
    def __init__(self, studio, file: Path):
        self.studio, self.file, self.facts = studio, file, None
        self.events, self.stop, self.closed, self.mine = SimpleQueue(), Event(), False, False
        px = self.px = studio.px
        top = self.top = reels_sheet.Sheet(studio.window)
        theme.window(top, "Legenda do post")
        top.protocol("WM_DELETE_WINDOW", self.close)
        body = tk.Frame(top, bg=theme.BG)
        body.pack(fill="both", expand=True, padx=px(20), pady=px(16))
        self.told = tk.StringVar(master=top, value="Olhando o arquivo… Leva cerca de 1 minuto. Se preferir, já pode escrever.")
        studio.flow(body, variable=self.told, bg=theme.BG).pack(fill="x", pady=(0, px(12)))
        studio.label(body, "Sobre o que é o post?", bg=theme.BG, bold=True).pack(anchor="w", pady=(0, px(4)))
        row = tk.Frame(body, bg=theme.BG)
        row.pack(fill="x")
        self.again = studio.button(row, "Outra versão", self.write, style="Bg.Primary.TButton")
        self.again.pack(side="right", padx=(px(8), 0))
        self.about = ttk.Entry(row, font=theme.BODY)
        self.about.pack(side="left", fill="x", expand=True)
        self.about.bind("<Return>", lambda _event: self.write())
        self.about.bind("<KeyRelease>", self.typed_about)
        studio.label(body, "Jeito de falar", bg=theme.BG, bold=True).pack(anchor="w", pady=(px(12), px(4)))
        line = tk.Frame(body, bg=theme.BG)
        line.pack(fill="x")
        self.tone = tk.StringVar(master=top, value=engine.TONES[0])
        for index, name in enumerate(engine.TONES):
            line.grid_columnconfigure(index, weight=1, uniform="tom")
            ttk.Radiobutton(line, text=name, value=name, variable=self.tone, command=self.write, style="Bg.Segment.TRadiobutton").grid(
                row=0, column=index, sticky="ew", padx=1)
        head = tk.Frame(body, bg=theme.BG)
        head.pack(fill="x", pady=(px(12), px(4)))
        studio.label(head, "Legenda (pode mudar à vontade)", bg=theme.BG, bold=True).pack(side="left")
        self.count = tk.StringVar(master=top)
        studio.label(head, variable=self.count, color=theme.MUTED, bg=theme.BG).pack(side="right")
        foot = tk.Frame(body, bg=theme.BG)
        foot.pack(side="bottom", fill="x", pady=(px(12), 0))
        self.copy_button = studio.button(foot, "Copiar legenda", self.copy, style="Bg.Primary.TButton")
        self.copy_button.pack(side="right")
        studio.button(foot, "Pôr no calendário…", self.plan, style="Bg.TButton").pack(side="right", padx=(0, px(8)))
        self.text = tk.Text(body, height=9, wrap="word", undo=True, padx=px(10), pady=px(8))
        theme.text_widget(self.text)
        self.text.pack(fill="both", expand=True)
        self.text.bind("<KeyRelease>", self.typed)
        theme.fit(top, 640, 480, parent=studio.window)
        self.about.focus_set()
        Thread(target=self.look, daemon=True).start()
        self.poll()

    def look(self) -> None:
        try:
            self.events.put(("pronto", engine.look(self.studio.root, self.file, lambda text: self.events.put(("aviso", text)), self.stop.is_set)))
        except Exception as error:
            self.events.put(("erro", error))

    def poll(self) -> None:
        if self.closed:
            return
        try:
            while True:
                kind, value = self.events.get_nowait()
                if kind == "aviso":
                    self.told.set(value + " Se preferir, já pode escrever.")
                    continue
                self.facts = value if kind == "pronto" else engine.Facts()
                if kind == "pronto" and value.subject and not self.about.get().strip():
                    self.about.insert(0, value.subject)
                    self.guessed = value.subject
                if kind == "pronto" and (value.subject or value.written or value.spoken):
                    self.told.set("Confira o assunto: se o app entendeu errado, escreva o certo e clique em Outra versão.")
                    if not self.mine:
                        self.write()
                else:
                    self.told.set("Não consegui entender o assunto sozinho. Escreva em poucas palavras e clique em Outra versão.")
        except Empty:
            pass
        self.top.after(80, self.poll)

    guessed = ""

    def typed_about(self, event) -> None:
        if event.keysym not in ("Return", "Tab") and self.about.get().strip() and self.facts is None:
            self.told.set("Aperte Enter para montar a legenda com o que você escreveu.")

    def typed(self, _event=None) -> None:
        self.mine = True
        self.counted()

    def counted(self) -> None:
        size = len(self.text.get("1.0", "end-1c"))
        self.count.set(f"{size} de {LIMIT} letras" + (": passou do limite" if size > LIMIT else ""))

    def write(self) -> None:
        about = self.about.get().strip()
        if not about and self.facts is None:
            self.told.set("Ainda estou olhando o arquivo. Espere um pouco ou escreva o assunto.")
            return
        facts = self.facts or engine.Facts()
        if about != self.guessed and about:  # a pessoa corrigiu: o nicho que a IA achou também pode estar errado
            facts = engine.Facts(niche=engine.niche_of(about) or (facts.niche if not self.guessed else ""))
        try:
            post = engine.write(facts, self.tone.get(), "" if about == self.guessed else about, getattr(self, "last", ""))
        except engine.PostError as error:
            self.told.set(str(error))
            return
        self.last, self.mine = post.text, False
        self.text.edit_separator()
        self.text.delete("1.0", "end")
        self.text.insert("1.0", post.whole())
        self.text.edit_separator()
        self.counted()

    def copy(self) -> None:
        words = self.text.get("1.0", "end-1c").strip()
        if words:
            self.top.clipboard_clear()
            self.top.clipboard_append(words)
            self.told.set("Copiada. Agora é só colar no post.")

    def plan(self) -> None:
        import reels_calendar_window
        words = self.text.get("1.0", "end-1c").strip()
        self.close()
        reels_calendar_window.open_calendar(self.studio, self.file, words)

    def close(self) -> None:
        self.closed = True
        self.stop.set()
        self.top.destroy()
