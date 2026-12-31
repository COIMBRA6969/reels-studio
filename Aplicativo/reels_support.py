"""Import silent support clips from the selected reference or Wikimedia Commons."""

from contextlib import ExitStack
from pathlib import Path
from queue import Empty, Queue
import re
import shutil
import tempfile
from threading import Thread
import tkinter as tk
from tkinter import ttk
from uuid import uuid4

import reels_sheet
import reels_theme as theme


def save_support_clip(root: Path, source, report, *, tools: Path | None = None,
                      min_quality: str = "any") -> tuple[Path, float]:
    from editar_reels import color_conversion, ffmpeg, stream, video_duration
    from reels_reference import _probe
    from reels_links import local_reference

    tools = tools or root / "Ferramentas" / "ffmpeg"
    encoder = str(tools / "ffmpeg.exe")
    folder = root / "Referencias" / "Apoio"
    temp = root / "Temp"
    for directory in (folder, temp):
        directory.mkdir(parents=True, exist_ok=True)
        if directory.resolve() != directory:
            raise ValueError("Escolha pastas locais para os arquivos de apoio e temporários.")
    with ExitStack() as stack:
        scratch = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="apoio_", dir=temp)))
        if isinstance(source, Path):
            media, label = source.resolve(strict=True), "Referência"
        elif isinstance(source, str):
            media = stack.enter_context(local_reference(root, source, report))
            label = "Referência"
        else:
            from reels_stock import download_clip

            media = download_clip(source, scratch / ("fonte" + source.extension), report=report)
            label = Path(source.title.removeprefix("File:")).stem
        info = _probe(media, tools)
        video = stream(info, "video")
        duration = video_duration(info)
        if not 0 < duration <= 1800:
            raise ValueError("Escolha um clipe de apoio com até 30 minutos.")
        report("Preparando a imagem da cena de apoio…")
        staged = scratch / "apoio.mp4"
        args = ["-protocol_whitelist", "file,pipe", "-i", media, "-map", "0:V:0", "-an", "-sn", "-dn",
                "-map_metadata", "-1", "-movflags", "+faststart"]
        try:
            ffmpeg(encoder, [*args, "-c:v", "copy", staged])
        except RuntimeError:
            # Some Ogg/WebM codecs do not fit inside MP4. Encode only in that case.
            standard = color_conversion(encoder, video, media.name)
            ffmpeg(encoder, [*args, "-vf", standard + ",scale=trunc(iw/2)*2:trunc(ih/2)*2",
                            "-c:v", "libx264", "-crf", "16", "-preset", "fast", "-pix_fmt", "yuv420p",
                            "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
                            "-color_range", "tv", staged])
        staged_info = _probe(staged, tools)
        saved_video = stream(staged_info, "video")
        if min_quality != "any":
            from reels_stock import QUALITY_MINIMUMS, resolution_tier

            if resolution_tier(saved_video["width"], saved_video["height"]) < QUALITY_MINIMUMS[min_quality]:
                raise ValueError("O arquivo recebido tem resolução menor que a selecionada na busca.")
        duration = video_duration(staged_info)
        label = re.sub(r"[^\w -]", " ", label).strip()[:52].rstrip() or "Vídeo"
        saved = folder / f"{label} {uuid4().hex[:8]}.mp4"
        pending = None
        try:
            with tempfile.NamedTemporaryFile(prefix=".apoio_", suffix=".part", dir=folder, delete=False) as output:
                pending = Path(output.name)
                with staged.open("rb") as data:
                    shutil.copyfileobj(data, output)
            pending.rename(saved)
        finally:
            if pending is not None:
                pending.unlink(missing_ok=True)
    return saved, duration


def open_support(parent, root: Path, reference, on_added, *, photo_reaction=None) -> tk.Toplevel:
    """Search and import a visual insert without blocking Tk or opening a browser."""
    from reels_stock import resolution_tier, search_clips

    panel = reels_sheet.Sheet(parent)
    theme.window(panel, "Cenas de apoio")
    panel.transient(parent)
    panel.grab_set()
    px = lambda value: theme.px(panel, value)
    events = Queue()
    busy = False
    timer = None
    listings = []
    prepared = {}
    phrase = tk.StringVar(master=panel)
    quality_options = {"Full HD ou melhor": "1080p", "Somente 4K": "4k", "Qualquer qualidade": "any"}
    quality = tk.StringVar(master=panel, value=next(iter(quality_options)))
    status = tk.StringVar(master=panel)
    properties = tk.StringVar(master=panel)
    page = theme.ScrollPage(panel)
    page.pack(fill="both", expand=True)
    frame = ttk.Frame(page.inner, padding=px(18))
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text="Cenas de apoio", font=theme.TITLE).pack(anchor="w")
    theme.autowrap(ttk.Label(frame, text="Adicione uma imagem sem som para ilustrar o seu Reel.",
                             style="Muted.TLabel", width=1)).pack(fill="x", pady=(0, px(12)))
    reference_row = ttk.Frame(frame)
    if reference is not None:
        reference_row.pack(fill="x", pady=(0, px(14)))
    ref_btn = ttk.Button(reference_row, text="Usar o vídeo da referência", style="Bg.TButton")
    ref_btn.pack(side="left")
    reaction_btn = None
    if photo_reaction is not None:
        reaction_btn = ttk.Button(reference_row, text="Foto + reação", style="Bg.TButton")
        reaction_btn.pack(side="left", padx=(px(8), 0))
    card = theme.Card(frame)
    card.pack(fill="both", expand=True)
    body = card.body
    theme.autowrap(ttk.Label(body, text="Descreva a cena para buscar um vídeo parecido no Wikimedia Commons.",
                             style="Card.TLabel", font=theme.BOLD, width=1)).pack(fill="x", pady=(0, px(6)))
    line = ttk.Frame(body, style="Card.TFrame")
    line.pack(fill="x")
    query = ttk.Entry(line, textvariable=phrase, font=theme.BODY)
    query.pack(side="left", fill="x", expand=True)
    search = ttk.Button(line, text="Buscar cena parecida")
    search.pack(side="left", padx=(px(8), 0))
    filter_row = ttk.Frame(body, style="Card.TFrame")
    filter_row.pack(fill="x", pady=(px(10), 0))
    ttk.Label(filter_row, text="Resolução da fonte", style="Muted.Card.TLabel").pack(side="left")
    quality_choice = ttk.Combobox(filter_row, textvariable=quality, values=tuple(quality_options),
                                  state="readonly", width=20, font=theme.BODY)
    quality_choice.pack(side="left", padx=(px(8), 0))
    result_area = ttk.Frame(body, style="Card.TFrame")
    result_area.pack(fill="both", expand=True, pady=(px(10), px(6)))
    results = tk.Listbox(result_area, height=6, width=1, exportselection=False, activestyle="none")
    theme.text_widget_list(results)
    results.pack(side="left", fill="both", expand=True)
    scroll = ttk.Scrollbar(result_area, command=results.yview)
    scroll.pack(side="right", fill="y", padx=(px(4), 0))
    results.configure(yscrollcommand=theme.autoscroll(scroll, results))
    theme.autowrap(ttk.Label(body, textvariable=properties, style="Muted.Card.TLabel", width=1)).pack(fill="x")
    actions = ttk.Frame(frame)
    actions.pack(anchor="e", pady=(px(12), 0))
    preview = ttk.Button(actions, text="Ver clipe", style="Bg.TButton")
    preview.pack(side="left")
    add = ttk.Button(actions, text="Adicionar clipe escolhido", style="Bg.Primary.TButton")
    add.pack(side="left", padx=(px(8), 0))
    theme.autowrap(ttk.Label(frame, textvariable=status, width=1)).pack(fill="x", pady=(px(8), 0))

    def selected_clip():
        selection = results.curselection()
        return listings[selection[0]] if selection else None

    def refresh() -> None:
        search.configure(state="disabled" if busy else "normal")
        ref_btn.configure(state="normal" if reference is not None and not busy else "disabled")
        if reaction_btn is not None:
            reaction_btn.configure(state="disabled" if busy else "normal")
        query.configure(state="disabled" if busy else "normal")
        quality_choice.configure(state="disabled" if busy else "readonly")
        clip = selected_clip()
        for button in (preview, add):
            button.configure(state="normal" if clip is not None and not busy else "disabled")
        if clip is None:
            properties.set("")
            return
        license_name = "Domínio público" if clip.license == "Public domain" else clip.license
        crop_width = min(clip.width, clip.height * 9 // 16)
        crop_height = min(clip.height, clip.width * 16 // 9)
        properties.set(f"{license_name} · Se recortar em 9:16, a área da fonte fica em {crop_width}×{crop_height}.")

    def close() -> None:
        if busy:
            return
        if timer is not None:
            panel.after_cancel(timer)
        panel.destroy()

    def background(kind, activity, message) -> None:
        nonlocal busy
        if busy:
            return
        busy = True
        status.set(message)
        refresh()

        def run() -> None:
            try:
                result = activity()
            except Exception as exc:
                detail = " ".join(str(exc).split())[:350]
                events.put(("error", detail or "Não consegui preparar a cena de apoio."))
            else:
                events.put((kind, result))

        try:
            Thread(target=run, daemon=False).start()  # pode estar salvando um clipe
        except RuntimeError:
            busy = False
            status.set("Não consegui iniciar esta etapa. Tente novamente.")
            refresh()

    def find() -> None:
        topic = phrase.get().strip()
        if not topic:
            status.set("Escreva o que você quer mostrar. Exemplo: café sendo servido.")
            return
        minimum = quality_options[quality.get()]
        background("list", lambda: search_clips(topic, min_quality=minimum),
                   "Buscando clipes e verificando a resolução das fontes…")

    def import_clip(source) -> None:
        background("added", lambda: save_support_clip(root, source, lambda line: events.put(("status", line))),
                   "Preparando a cena de apoio…")

    def open_stock_preview(path) -> None:
        from reels_preview import open_preview

        tools = root / "Ferramentas" / "ffmpeg"
        try:
            open_preview(panel, path, tools / "ffmpeg.exe", tools / "ffprobe.exe")
            status.set("Veja a cena e adicione se ela servir para o seu Reel.")
        except (OSError, RuntimeError, ValueError) as exc:
            status.set(f"Não consegui abrir a prévia. {exc}")

    def use_selected(kind: str) -> None:
        clip = selected_clip()
        if busy or clip is None:
            return
        ready = prepared.get(clip.url)
        if ready is not None and ready[0].is_file():
            if kind == "preview":
                open_stock_preview(ready[0])
            else:
                on_added(*ready)
                close()
            return
        minimum = quality_options[quality.get()]

        def prepare():
            ready = save_support_clip(root, clip, lambda line: events.put(("status", line)), min_quality=minimum)
            return clip.url, ready

        background(kind, prepare, "Preparando a cena escolhida…")

    def change_quality(_event) -> None:
        listings.clear()
        results.delete(0, tk.END)
        status.set("Clique em Buscar cena parecida para aplicar o filtro.")
        refresh()

    def use_reaction() -> None:
        close()
        photo_reaction()

    def poll() -> None:
        nonlocal busy, timer, listings
        timer = None
        try:
            while True:
                kind, value = events.get_nowait()
                if kind == "status":
                    status.set(value)
                    continue
                busy = False
                if kind == "error":
                    status.set(value)
                elif kind == "list":
                    listings = value
                    results.delete(0, tk.END)
                    for clip in listings:
                        tier = ("", "Full HD · ", "4K · ")[resolution_tier(clip.width, clip.height)]
                        orientation = ("vertical" if clip.height > clip.width else
                                       "horizontal" if clip.width > clip.height else "quadrado")
                        results.insert(tk.END, f"{tier}{clip.width}×{clip.height} · {orientation} · {clip.title}")
                    if listings:
                        results.selection_set(0)
                    status.set(f"{len(listings)} resultado(s). Escolha um clipe para ver ou adicionar." if listings
                               else "Nenhum clipe nessa qualidade. Tente outro filtro ou palavras em inglês.")
                elif kind == "preview":
                    key, ready = value
                    prepared[key] = ready
                    open_stock_preview(ready[0])
                elif kind == "add_stock":
                    _, ready = value
                    on_added(*ready)
                    close()
                    return
                elif kind == "added":
                    on_added(*value)
                    close()
                    return
                refresh()
        except Empty:
            timer = panel.after(110, poll)

    ref_btn.configure(command=lambda: import_clip(reference))
    if reaction_btn is not None:
        reaction_btn.configure(command=use_reaction)
    search.configure(command=find)
    preview.configure(command=lambda: use_selected("preview"))
    add.configure(command=lambda: use_selected("add_stock"))
    results.bind("<<ListboxSelect>>", lambda _: refresh())
    query.bind("<Return>", lambda _: find())
    quality_choice.bind("<<ComboboxSelected>>", change_quality)
    panel.protocol("WM_DELETE_WINDOW", close)
    poll()
    refresh()
    page.request()
    theme.fit(panel, 640, 560, parent=parent)
    panel.minsize(min(px(600), panel.winfo_screenwidth() - 40), min(px(420), panel.winfo_screenheight() - 90))
    query.focus_set()
    return panel
