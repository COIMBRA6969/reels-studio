"""O que fazer com o que a pessoa solta na janela: depende da aba aberta e do que já está nela."""
from __future__ import annotations

import io
from pathlib import Path
import re
from threading import Thread
import tkinter as tk

import reels_theme as theme
from reels_photos import PHOTO_SUFFIXES

VIDEOS = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"}
SOUNDS = {".mp3", ".m4a", ".aac", ".wav", ".ogg", ".opus", ".flac", ".wma"}
TYPES = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp", "GIF": ".gif", "BMP": ".bmp"}


def kinds(paths) -> tuple[list[Path], list[Path], list[Path]]:
    """(fotos, vídeos, sons) que existem mesmo."""
    files = [Path(path) for path in paths]
    files = [path for path in files if path.is_file()]
    return tuple([path for path in files if path.suffix.casefold() in group] for group in (PHOTO_SUFFIXES, VIDEOS, SOUNDS))


def keep(root, name: str, data: bytes) -> Path | None:
    """Guarda em Fotos a foto que o navegador entregou. None se não for foto de verdade."""
    from PIL import Image
    try:
        with Image.open(io.BytesIO(data)) as image:
            suffix = TYPES.get(image.format)
            image.verify()
    except Exception:
        return None
    if suffix is None:
        return None
    stem = re.sub(r"[^\w .()-]+", " ", Path(name).stem).strip(" .")[:60] or "Foto da internet"
    folder, number = Path(root) / "Fotos", 1
    folder.mkdir(exist_ok=True)
    while True:
        path = folder / f"{stem}{'' if number == 1 else f' ({number})'}{suffix}"
        try:
            with path.open("xb") as out:
                out.write(data)
            return path
        except FileExistsError:
            number += 1


def received(studio, found: dict) -> None:
    """Chamado pelo reels_drop_ole: arquivos, fotos do navegador ou links."""
    if found["arquivos"]:
        arrive(studio, found["arquivos"])
        return
    try:
        saved = [path for name, data in found["dados"] if (path := keep(studio.root, name, data)) is not None]
    except OSError:
        studio.show_status("Não consegui guardar essa foto. Confira se há espaço no disco.", error=True)
        return
    if saved:
        arrive(studio, saved)
        return
    if not found["links"]:
        studio.show_status("Não consegui pegar isso. Salve no computador e arraste o arquivo.", error=True)
        return
    tell(studio, "Baixando a foto que você soltou…")
    box: list = []

    def work() -> None:
        from reels_photo_link import PhotoLinkError, fetch
        problem = ""
        for link in found["links"]:
            try:
                box.append(fetch(studio.root, link))
                return
            except PhotoLinkError as error:
                problem = str(error)
            except Exception:
                problem = "Não consegui baixar essa foto. Salve no computador e arraste o arquivo."
        box.append(problem)

    def check() -> None:
        if not studio.window.winfo_exists():
            return
        if not box:
            studio.window.after(120, check)
        elif isinstance(box[0], str):
            tell(studio, box[0], error=True)
        else:
            tell(studio, "")
            arrive(studio, box[0])

    Thread(target=work, daemon=True).start()
    check()


def tell(studio, text: str, *, error: bool = False) -> None:
    """Escreve onde a pessoa está olhando."""
    for name, page in (("photo", "photo_page"), ("cut", "cutter")):
        if studio.pages[name].winfo_manager():
            getattr(studio, page).status.set(text)
            return
    studio.show_status(text, error=error)


def ask(studio, title: str, options) -> None:
    """Perguntinha ao lado do mouse, só quando há mais de um jeito de usar."""
    window = studio.window
    menu = tk.Menu(window, tearoff=False, background=theme.CARD, foreground=theme.TEXT, activebackground=theme.ACCENT,
                   activeforeground=theme.ON_ACCENT, disabledforeground=theme.MUTED, font=theme.BODY)
    menu.add_command(label=title, state="disabled")
    menu.add_separator()
    for text, action in options:
        menu.add_command(label=text, command=action)
    studio.drop_menu = menu
    window.focus_force()
    menu.tk_popup(window.winfo_pointerx(), window.winfo_pointery())


def top_sheet(studio):
    from reels_sheet import Sheet
    found = [child._sheet for child in studio.window.winfo_children() if isinstance(getattr(child, "_sheet", None), Sheet)]
    return found[-1] if found else None


PHOTO_TYPES = {".psd", ".jpg", ".jpeg", ".jfif", ".png", ".webp", ".bmp", ".gif", ".tif", ".tiff", ".heic", ".heif", ".avif"}


def open_sent(studio, path: Path) -> None:
    if path.suffix.casefold() in PHOTO_TYPES:
        studio.show_page("photo")
        studio.photo_page.open_photo(path)
    elif path.suffix.casefold() != ".reels":
        studio.cut_file(path)
    else:
        studio.show_page("cut")
        studio.cutter.open_received(path)


def arrive(studio, paths) -> None:
    photos, videos, sounds = kinds(paths)
    sheet = top_sheet(studio)
    sent = next((Path(path) for path in paths if Path(path).suffix.casefold() in (".psd", ".reels") and Path(path).is_file()), None)
    if sent is not None and sheet is None:  # edição que alguém mandou para continuar
        open_sent(studio, sent.resolve())
        return
    if sheet is not None:  # uma janelinha aberta por cima recebe primeiro
        take = getattr(sheet, "take", None)
        if take is None or not take(photos, videos, sounds):
            studio.window.bell()
        return
    if studio.pages["photo"].winfo_manager() and photos:
        in_photo(studio, photos)
    elif studio.pages["cut"].winfo_manager() and (photos or videos or sounds):
        in_cut(studio, photos, videos, sounds)
    else:
        studio.dropped([str(path) for path in paths])


def in_photo(studio, photos) -> None:
    page = studio.photo_page
    if page.job is not None:
        page.status.set("Espere terminar para soltar outra foto.")
        return
    options = []
    if len(photos) > 1:
        options.append((f"Fazer uma montagem com as {len(photos)}", lambda: page.pick_join([str(path) for path in photos])))
    if page.state is not None:
        options.append(("Colocar em cima desta foto", lambda: [page.add_picture(path) for path in photos]))
    if not options:
        page.open_photo(photos[0].resolve())
        return
    options.append(("Abrir no lugar desta" if page.state is not None else "Abrir só a primeira", lambda: page.open_photo(photos[0].resolve())))
    ask(studio, "O que fazer com a foto?" if len(photos) == 1 else f"O que fazer com as {len(photos)} fotos?", options)


def in_cut(studio, photos, videos, sounds) -> None:
    page = studio.cutter
    if page.job is not None:
        page.status.set("Espere terminar para soltar outro arquivo.")
        return
    if not page.ready():
        if videos:
            page.load_videos(videos) if len(videos) > 1 else page.open_video(videos[0])
        else:
            page.status.set("Solte um vídeo primeiro. Depois dá para soltar fotos e músicas em cima dele.")
        return
    if videos:
        options = [("Juntar no final", lambda: page.join_videos(videos))]
        if len(videos) == 1:
            options += [("Pôr como telinha por cima", lambda: page.load_inset_file(videos[0])),
                        ("Abrir no lugar deste", lambda: page.open_video(videos[0]))]
        ask(studio, "O que fazer com o vídeo?" if len(videos) == 1 else f"O que fazer com os {len(videos)} vídeos?", options)
    elif photos:
        for path in photos:
            page.add_picture(path)
    else:
        options = [("Música de fundo", lambda: page.load_music(sounds[0])), ("Som neste momento", lambda: page.load_sound(sounds[0]))]
        ask(studio, "Usar este som como…", options)
