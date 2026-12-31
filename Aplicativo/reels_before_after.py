"""Antes e depois de um Reel: o original e o pronto lado a lado num vídeo só, com o som do pronto."""
from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import tempfile
from threading import Thread
from tkinter import messagebox
import traceback

VIDEOS = {".mp4", ".mov", ".m4v"}
CELL = (540, 960)
QUIET = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS
NOTE = "Os dois começam juntos. Se o Reel cortou pedaços, eles ficam em momentos diferentes."


def originals(root: Path, video: Path) -> list[Path]:
    """Os arquivos que entraram no Reel, na ordem, guardados em Processados."""
    from reels_postcheck import find_sources

    return sorted(find_sources(root, video), key=lambda item: item.name.casefold())[:40]


def labels(target: Path) -> Path:
    """Nomes em cima de cada lado e o aviso embaixo, numa imagem transparente."""
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGBA", (CELL[0] * 2, CELL[1]), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)

    def write(x: int, y: int, text: str, size: int) -> None:
        try:
            font = ImageFont.truetype("segoeuib.ttf", size)
        except OSError:
            font = ImageFont.load_default(size)
        left, top, right, bottom = draw.textbbox((x, y), text, font=font, anchor="mm")
        draw.rounded_rectangle((left - 12, top - 8, right + 12, bottom + 8), 10, fill=(0, 0, 0, 175))
        draw.text((x, y), text, font=font, fill="white", anchor="mm")

    write(CELL[0] // 2, 36, "Original", 30)
    write(CELL[0] + CELL[0] // 2, 36, "Pronto", 30)
    write(CELL[0], CELL[1] - 30, NOTE, 22)
    image.save(target)
    return target


def make(root: Path, sources: list[Path], result: Path, folder: Path) -> Path:
    import reels_compare
    from reels_photos import read_photo

    inputs, lengths, pictures = [], [], []
    for source in sources:
        try:
            if source.suffix.casefold() in VIDEOS:
                lengths.append(reels_compare._probe(root, source)["seconds"])
                inputs += ["-i", str(source)]
            else:  # foto: vira PNG para o ffmpeg ler qualquer tipo que o app aceita
                copy = folder / f"foto{len(pictures)}.png"
                read_photo(source, max_edge=CELL[1]).save(copy)
                pictures.append(copy)
                lengths.append(3.0)
                inputs += ["-loop", "1", "-framerate", "30", "-t", "3", "-i", str(copy)]
        except Exception:
            continue
    if not lengths:
        raise ValueError("Não consegui abrir o original.")
    count = len(lengths)
    finished = reels_compare._probe(root, result)["seconds"]
    longest = max(sum(lengths), finished)
    fit = (f"scale={CELL[0]}:{CELL[1]}:force_original_aspect_ratio=decrease,"
           f"pad={CELL[0]}:{CELL[1]}:-1:-1,setsar=1,fps=30,format=yuv420p")
    hold = f"tpad=stop_mode=clone:stop_duration={longest:.3f}"
    chain = "".join(f"[{index}:V:0]{fit}[p{index}];" for index in range(count))
    chain += "".join(f"[p{index}]" for index in range(count)) + f"concat=n={count}:v=1:a=0,{hold}[before];"
    chain += f"[{count}:V:0]{fit},{hold}[after];[before][after]hstack[both];[both][{count + 1}:v]overlay,format=yuv420p[v]"
    output = folder / "antes e depois.mp4"
    tool = Path(root) / "Ferramentas" / "ffmpeg" / "ffmpeg.exe"
    subprocess.run([str(tool), "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-filter_complex_threads", "2",
                    *inputs, "-i", str(result), "-i", str(labels(folder / "nomes.png")), "-filter_complex", chain,
                    "-map", "[v]", "-map", f"{count}:a:0?", "-t", f"{longest:.3f}", "-c:v", "libx264", "-preset",
                    "veryfast", "-crf", "22", "-threads", "4", "-c:a", "aac", "-movflags", "+faststart", str(output)],
                   check=True, capture_output=True, stdin=subprocess.DEVNULL, timeout=900, creationflags=QUIET)
    return output


def show(studio, video: Path | None) -> None:
    """Monta fora da janela e abre no player do app."""
    if video is None or getattr(studio, "comparing_before", False):
        return
    root = studio.root
    sources = originals(root, video)
    if not sources:
        messagebox.showinfo("Antes e depois", "Não encontrei o original deste vídeo na pasta Processados.",
                            parent=studio.window)
        return
    scratch = root / "Temp"
    scratch.mkdir(exist_ok=True)
    for old in scratch.glob("previa_antes_*"):
        shutil.rmtree(old, ignore_errors=True)
    folder = Path(tempfile.mkdtemp(prefix="previa_antes_", dir=scratch))
    box: list = []
    studio.comparing_before = True
    studio.gallery_note.set("Montando o antes e depois…")
    studio.show_status("Montando o antes e depois…")

    def work() -> None:
        try:
            box.append((True, make(root, sources, video, folder)))
        except Exception:
            box.append((False, traceback.format_exc()))

    def check() -> None:
        if not box:
            studio.window.after(200, check)
            return
        studio.comparing_before = False
        done, value = box[0]
        studio.gallery_note.set("")
        if done:
            studio.show_status(NOTE)
            studio.video_preview(value)
        else:
            studio.history.append(value)
            studio.show_status("Não consegui montar o antes e depois.", error=True)
            messagebox.showinfo("Antes e depois", "Não consegui montar o antes e depois desses vídeos.",
                                parent=studio.window)

    Thread(target=work, daemon=True).start()
    studio.window.after(200, check)
