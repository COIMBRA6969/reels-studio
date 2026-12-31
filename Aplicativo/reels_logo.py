"""Sua logo: uma imagem no canto dos próximos vídeos. Fica guardada junto das configurações."""
from __future__ import annotations

import json
from pathlib import Path
import traceback

from PIL import Image

import reels_overlay
import reels_theme as theme


def _picture(root: Path) -> Path:
    return theme.preference_path(root).with_name("reels_logo.png")


def saved(root: Path) -> tuple[Path, str] | None:
    """A imagem guardada e o canto, ou None quando não há logo."""
    picture = _picture(root)
    if not picture.is_file():
        return None
    try:
        corner = json.loads(picture.with_suffix(".json").read_text(encoding="utf-8")).get("canto")
    except (OSError, ValueError, AttributeError):
        corner = None
    return picture, corner if corner in reels_overlay.CORNERS else "direita"


def choose(root: Path, source: Path) -> None:
    """Guarda uma cópia: a logo continua valendo mesmo se o arquivo original sair do lugar."""
    with Image.open(source) as image:
        image = image.convert("RGBA")
        image.thumbnail((1000, 1000))
        image.save(_picture(root), "PNG")


def place(root: Path, corner: str) -> None:
    _picture(root).with_suffix(".json").write_text(json.dumps({"canto": corner}), encoding="utf-8")


def remove(root: Path) -> None:
    _picture(root).unlink(missing_ok=True)


def stamp(root: Path, video: Path, events) -> str | None:
    """Cola a logo no vídeo que acabou de ser criado. Devolve o aviso, se houver; o vídeo nunca se perde."""
    logo = saved(root)
    if logo is None:
        return None
    try:
        events.put(("status", "Colocando a sua logo…"))
        picture, corner = logo
        width, height, _seconds = reels_overlay.facts(root, video)
        item = reels_overlay.logo_sticker(picture, corner, (width, height))
        note = None
        if reels_overlay.covered_caption(root, video, [item]) is not None:
            other = corner.removeprefix("baixo_")
            if other != corner:  # embaixo ficam as legendas
                corner, note = other, "A logo cobria a legenda; coloquei em cima."
                item = reels_overlay.logo_sticker(picture, corner, (width, height))
            else:
                note = "Confira se a logo não ficou em cima de um texto."
        reels_overlay.apply(root, video, [item], video)
        return note
    except Exception:
        events.put(("log", traceback.format_exc()))
        return "Não consegui colocar a logo; o vídeo ficou sem ela."
