""""Como quer salvar?" nos vídeos: as escolhas da janela e o acerto final do arquivo.

Full HD e Alta não mexem no vídeo: ele sai como o motor criou. 720p, Média e Leve passam uma vez pelo ffmpeg.
"""
from __future__ import annotations

from dataclasses import replace
import os
from pathlib import Path
import subprocess
import tempfile
import traceback

import reels_formats
import reels_names
import reels_overlay
import reels_post_fit

QUALITIES = {"alta": "Alta", "media": "Média", "leve": "Leve"}
RATES = {"alta": 20, "media": 25, "leve": 29}  # CRF do x264: maior = arquivo menor
ABOUT = {"alta": "Alta é o indicado para postar.", "media": "Média: arquivo menor, quase sem diferença.",
         "leve": "Leve: arquivo bem menor, com menos detalhe. Bom para mandar por mensagem."}
QUIET = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS


def smaller(width: int, height: int, edge: int = 720) -> tuple[int, int]:
    """O mesmo formato com o lado menor em ``edge``; nunca aumenta."""
    factor = min(1.0, edge / min(width, height))
    return round(width * factor / 2) * 2, round(height * factor / 2) * 2


def finish(root: Path, video: Path, small: bool, quality: str, events=None, target: Path | None = None) -> str | None:
    """Aplica 720p e a qualidade escolhida. Devolve o aviso, se houver; o vídeo nunca se perde."""
    if target is None and not small and quality == "alta":
        return None
    try:
        width, height, _seconds = reels_overlay.facts(root, video)
        if small:
            width, height = smaller(width, height)
        if events is not None:
            events.put(("status", "Deixando no tamanho e na qualidade escolhidos…"))
        (Path(root) / "Temp").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="reel_", dir=Path(root) / "Temp") as folder:
            made = Path(folder) / "pronto.mp4"
            subprocess.run([str(Path(root) / "Ferramentas" / "ffmpeg" / "ffmpeg.exe"), "-hide_banner", "-loglevel", "error",
                            "-nostdin", "-i", str(video), "-map", "0:V:0", "-map", "0:a?",
                            "-vf", f"scale={width}:{height}:flags=lanczos,format=yuv420p", "-c:v", "libx264",
                            "-preset", "fast", "-crf", str(RATES[quality]), "-threads", "4", "-c:a", "copy",
                            "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
                            "-color_range", "tv", "-movflags", "+faststart", "-map_metadata", "-1", str(made)],
                           check=True, capture_output=True, stdin=subprocess.DEVNULL, timeout=3600, creationflags=QUIET)
            os.replace(made, target or video)
        return None
    except Exception:
        if events is not None:
            events.put(("log", traceback.format_exc()))
        return "Não consegui aplicar o tamanho e a qualidade; o vídeo ficou em Full HD e qualidade alta."


# ---------- criar um Reel ----------
def _short_side(root: Path, file: Path) -> int:
    try:
        if file.suffix.casefold() in {".mp4", ".mov", ".m4v"}:
            return min(reels_overlay.facts(root, file)[:2])
        from PIL import Image

        with Image.open(file) as opened:
            return min(opened.size)
    except Exception:  # sem saber o tamanho, não oferece 4K
        return 0


def _seconds(studio) -> float:
    """Quanto as partes somam (fotos valem 3 s); 0 se ainda não der para saber."""
    total = 0.0
    for part in studio.parts:
        if part.suffix.casefold() not in {".mp4", ".mov", ".m4v"}:
            total += 3.0
            continue
        found = studio.thumbnails.get(part, studio.tools)
        whole = found[1] if found else None
        start, end = studio.trims.get(part, (0.0, None))
        if end is None:
            if not whole:
                return 0.0
            end = whole
        total += max(0.0, end - start)
    return total


def ask_reel(studio, go, action: str = "Criar meu Reel") -> None:
    """Pergunta resolução e qualidade e só então chama ``go``."""
    from reels_postcheck import photo_alert
    from reels_save_window import SaveWindow

    title, root = studio.post_choice.get(), studio.root
    post = reels_formats.POSTS[title]
    sizes = {"1080p": "Full HD (recomendado)", "720p": "720p (arquivo menor)"}
    if any(_short_side(root, part) >= 2160 for part in studio.parts):
        sizes["4k"] = "4K (bem mais demorado)"
    total = _seconds(studio)
    used = [*studio.parts, *([studio.music] if studio.music is not None else ())]
    alert = photo_alert(used)

    def note(chosen: dict) -> str:
        width, height = reels_post_fit.size(title, "4k" if chosen["resolucao"] == "4k" else "1080p")
        if chosen["resolucao"] == "720p":
            width, height = smaller(width, height)
        if post.seconds and total > post.seconds + .5:
            cut = " (os silêncios são cortados)" if studio.mode.get() == "fala" else ""
            return (f"Atenção: as partes somam {total:.0f} s{cut} e o {post.place} costuma aceitar até "
                    f"{post.seconds} s.\nVai sair em {width} × {height}.")
        if chosen["resolucao"] == "4k":
            return f"{title}, {width} × {height}.\n4K demora bem mais e usa muita memória do computador."
        return f"{title}, {width} × {height}.\n{ABOUT[chosen['qualidade']]}"

    def done(chosen: dict) -> None:
        studio.export_quality.set("4k" if chosen["resolucao"] == "4k" else "1080p")
        studio.save_small, studio.save_quality = chosen["resolucao"] == "720p", chosen["qualidade"]
        studio.show_post_size()
        go()

    studio.save_window = SaveWindow(studio.window, root, "reel", "Criar meu Reel",
                                    [("resolucao", "Resolução", sizes), ("qualidade", "Qualidade", QUALITIES)],
                                    done, action=action, note=note, alert=alert)


# ---------- preparar para postar ----------
def post_copy(video: Path, label: str) -> Path:
    base, number = f"{reels_names.shown(video)[:40]} {label}", 1
    while True:
        target = video.with_name(f"{base}{'' if number == 1 else f' {number}'}_EDITADO.mp4")
        if not target.exists():
            return target
        number += 1


def ask_post(studio, video: Path, title: str, width: int, height: int, fits: bool, adjust) -> None:
    """``fits``: já está no formato da rede. ``adjust`` leva para Cortar vídeo, como antes."""
    from threading import Thread
    from tkinter import messagebox
    from reels_postcheck import find_sources, photo_alert
    from reels_save_window import SaveWindow

    post = reels_formats.POSTS[title]
    rows, sizes = [], {"igual": f"Como está ({width} × {height})"}
    if not fits:
        rows.append(("como", "Enquadramento", {"cortar": "Eu ajusto em Cortar vídeo",
                                                "borrado": "Fazer agora (fundo borrado)"}))
        sizes = {"igual": f"Certo para postar ({post.width} × {post.height})"}
    if min(width, height) > 720:
        sizes["720p"] = "720p (arquivo menor)"
    rows += [("resolucao", "Resolução", sizes), ("qualidade", "Qualidade", QUALITIES)]

    def done(chosen: dict) -> None:
        if not fits and chosen["como"] == "cortar":
            adjust()
            return
        small, quality = chosen.get("resolucao") == "720p", chosen["qualidade"]
        if fits and not small and quality == "alta":
            messagebox.showinfo("Preparar para postar", f"Este vídeo já está no tamanho certo do {post.place} "
                                f"({post.name}). Vou abrir a pasta dele.", parent=studio.window)
            studio.open(video.parent)
            return
        target = post_copy(video, f"{post.place} {post.name.split(' (')[0]}".replace("/", " "))
        root, box = studio.root, []
        studio.gallery_note.set("Preparando a cópia para postar…")
        studio.show_status("Preparando a cópia para postar…")

        def work() -> None:
            try:
                source = video
                (root / "Temp").mkdir(exist_ok=True)
                with tempfile.TemporaryDirectory(prefix="reel_", dir=root / "Temp") as folder:
                    if not fits:
                        import reels_cut

                        made = reels_cut.cut(root, video, [(0.0, None)], look=reels_cut.Look(ratio=title, fit="blur"))
                        source = Path(folder) / "formato.mp4"
                        os.replace(made, source)
                    if not small and quality == "alta":
                        os.replace(source, target)
                    else:
                        box.append(finish(root, source, small, quality, target=target))
                box.append(None)
            except Exception:
                box.append(traceback.format_exc())

        def check() -> None:
            if worker.is_alive():
                studio.window.after(200, check)
                return
            if target.is_file():
                studio.gallery_note.set(f"Pronto para postar: {target.name}")
                studio.show_status(f"Pronto para postar: {target.name}")
                studio.refresh_gallery()
                studio.open(target.parent)
            else:
                studio.history.extend(item for item in box if item)
                messagebox.showinfo("Preparar para postar", "Não consegui preparar esse vídeo. Confira o espaço "
                                    "no disco e tente de novo.", parent=studio.window)

        worker = Thread(target=work, daemon=False)
        worker.start()
        studio.window.after(200, check)

    def note(chosen: dict) -> str:
        if chosen.get("como") == "cortar":
            return f"Abre Cortar vídeo já no formato do {post.place}, para você ajustar e salvar."
        same = fits and chosen["resolucao"] == "igual" and chosen["qualidade"] == "alta"
        return (f"O vídeo já está no tamanho certo do {post.place}: vou só abrir a pasta." if same else
                f"Faz uma cópia; o vídeo original continua.\n{ABOUT[chosen['qualidade']]}")

    studio.save_window = SaveWindow(studio.window, studio.root, "postar", f"{post.place}: {post.name}", rows, done,
                                    action="Continuar", note=note,
                                    alert=photo_alert([video, *find_sources(studio.root, video)]),
                                    off=lambda chosen: ("resolucao", "qualidade") if chosen.get("como") == "cortar" else ())


# ---------- capa do vídeo ----------
def ask_cover(studio, parent, width: int, height: int, go) -> None:
    """``go(tipo, qualidade, lado menor ou None)``."""
    from reels_save_window import SaveWindow

    sizes = {"cheio": f"Como o vídeo ({width} × {height})"}
    if min(width, height) > 720:
        small = smaller(width, height)
        sizes["720"] = f"Menor ({small[0]} × {small[1]})"
    studio.save_window = SaveWindow(
        parent, studio.root, "capa", "Salvar capa",
        [("tipo", "Formato", {"jpg": "JPG", "png": "PNG"}),
         ("qualidade", "Qualidade", {"95": "Alta", "85": "Média", "70": "Leve"}), ("tamanho", "Tamanho", sizes)],
        lambda chosen: go(chosen["tipo"], int(chosen["qualidade"]), 720 if chosen["tamanho"] == "720" else None),
        action="Salvar capa",
        note=lambda chosen: "PNG não perde nada, mas o arquivo fica bem maior." if chosen["tipo"] == "png" else
        "JPG com qualidade alta é o indicado para postar.",
        off=lambda chosen: ("qualidade",) if chosen["tipo"] == "png" else ())
