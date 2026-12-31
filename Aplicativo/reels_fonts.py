"""Letras que a pessoa pode usar: as do Windows e as que ela trouxer (.ttf, .otf), guardadas em Filtros/Letras."""
from __future__ import annotations

from functools import lru_cache
import os
from pathlib import Path
import re
import shutil

from PIL import ImageFont

KINDS = {".ttf", ".otf", ".ttc"}
MINE = Path(__file__).resolve().parent.parent / "Filtros" / "Letras"
# Letras de símbolos ou de outros alfabetos: na lista só atrapalham.
HIDDEN = re.compile(r"MDL2|Emoji|Symbol|Marlett|Webdings|Wingdings|Historic|Ext[BG]|Assets|Malgun|MingLiU|MS Gothic|Yu Gothic|JhengHei|YaHei|"
                    r"Yi Baiti|SimSun|Himalaya|Myanmar|Mongolian|Javanese|Leelawadee|Nirmala|PhagsPa|Tai Lue|Tai Le|Ebrima|Gadugi|Sylfaen|Fluent Icons")
STYLES = {"Regular": "", "Normal": "", "Bold": "negrito", "Italic": "itálico", "Oblique": "itálico", "Light": "fina", "Semilight": "meio fina",
          "Semibold": "meio negrito", "SemiBold": "meio negrito", "Black": "grossa", "ExtraBold": "bem negrito", "ExtraLight": "bem fina", "Heavy": "grossa", "Medium": "média", "Thin": "bem fina"}
folders = [MINE]
OURS = Path(__file__).resolve().parent / "letras"  # as que vêm com o app, livres


def _title(path: Path) -> str | None:
    """O nome da letra em português, ou None quando ela não escreve português."""
    try:
        font = ImageFont.truetype(str(path), 20)
        family, style = font.getname()
        empty = bytes(font.getmask("\U0010fffe"))
        if any(bytes(font.getmask(letter)) in (empty, b"") for letter in "Aaãç"):
            return None
    except (OSError, ValueError):
        return None
    if family and style and not style.startswith("Thin"):
        family = family.removesuffix(" Thin")  # letras do Google cortadas de uma só: "Montserrat Thin", "ExtraBold"
    words = [STYLES.get(word, word) for word in (style or "").split()]
    return " ".join([family or path.stem, *(word for word in words if word)])


@lru_cache(maxsize=4)
def _scan(places: tuple[Path, ...]) -> tuple[dict, dict]:
    own, system = {}, {}  # os dois últimos lugares são do Windows
    for index, place in enumerate(places):
        try:
            files = sorted(item for item in place.iterdir() if item.suffix.casefold() in KINDS)
        except OSError:
            continue
        for path in files:
            name = _title(path)
            if name and (index < len(places) - 2 or not HIDDEN.search(name)):
                (own if index < len(places) - 2 else system).setdefault(name, path)
    return own, system


def _places() -> tuple[Path, ...]:
    return (*folders, OURS, Path(os.environ.get("LOCALAPPDATA", "C:/")) / "Microsoft/Windows/Fonts", Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts")


def mine() -> dict[str, Path]:
    return _scan(_places())[0]


def every() -> dict[str, Path]:
    """Nome -> arquivo: primeiro as da pessoa, depois as do Windows em ordem alfabética."""
    own, system = _scan(_places())
    return {**own, **{name: system[name] for name in sorted(system, key=str.casefold) if name not in own}}


def find(name: str) -> Path | None:
    return every().get(name)


def bring(paths, folder: Path) -> tuple[list[str], list[str]]:
    """Copia letras para o app. Devolve (nomes novos, arquivos que não serviram)."""
    made, wrong = [], []
    if folder not in folders:
        folders.insert(0, folder)
    for path in map(Path, paths):
        name = _title(path) if path.suffix.casefold() in KINDS and path.is_file() and path.stat().st_size < 40 << 20 else None
        if name is None:
            wrong.append(path.name)
            continue
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / path.name
        if not target.exists() or target.stat().st_size != path.stat().st_size:
            shutil.copyfile(path, target)
        made.append(name)
    _scan.cache_clear()
    return made, wrong
