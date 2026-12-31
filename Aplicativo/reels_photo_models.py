"""Edições que a pessoa guardou para repetir com um clique: cores, texto, figurinhas e borda. Os modelos prontos ficam em reels_designs.

Os da pessoa ficam em Filtros/Modelos/<nome>.json. Corte, luzes e recorte são de cada foto e não entram.
"""
from __future__ import annotations

from dataclasses import asdict, replace
import json
import os
from pathlib import Path
import re
import shutil

from reels_photo_drafts import _made
from reels_photo_edit import FILTERS, POSTS, Border, Edits, Text
from reels_stickers import Sticker, picture_ok

OWN = ("lights", "zoom", "x", "y", "turns", "flip", "angle", "fill", "lean", "side", "area", "other")  # ficam como estão na foto
MOST = 30


def folder(root: Path) -> Path:
    return Path(root) / "Filtros" / "Modelos"


def names(root: Path) -> list[str]:
    try:
        return sorted((path.stem for path in folder(root).glob("*.json")), key=str.casefold)[:MOST]
    except OSError:
        return []


def keep(root: Path, name: str, state) -> str:
    """Guarda o que está na tela como modelo. Devolve o nome usado."""
    name = " ".join(re.sub(r"[^\w &+-]|_", " ", name).split())[:24].strip()
    if not name:
        raise ValueError("Escreva um nome para o modelo.")
    used, made, number = {item.casefold() for item in names(root)}, name, 1
    while made.casefold() in used:
        number += 1
        made = f"{name[:21]} {number}"
    if len(names(root)) >= MOST:
        raise ValueError(f"Você já tem {MOST} modelos. Apague um para guardar outro.")
    target = folder(root)
    target.mkdir(parents=True, exist_ok=True)
    stickers = []
    for index, item in enumerate(state.stickers):
        if item.kind == "esconder":  # cobre um rosto desta foto; em outra, cobriria o lugar errado
            continue
        data = asdict(item)
        if item.kind == "imagem":  # a logo vai junto: o arquivo dela pode sumir
            source = Path(item.content)
            data["content"] = f"{made}_{index}{source.suffix}"
            shutil.copyfile(source, target / data["content"])
        stickers.append(data)
    colors = {key: value for key, value in asdict(state.edits).items() if key not in OWN}
    partial = target / f".{made}.part"
    partial.write_text(json.dumps({"versao": 1, "ajustes": colors, "texto": asdict(state.text), "borda": asdict(state.border),
                                   "figurinhas": stickers}, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(partial, target / f"{made}.json")
    return made


def drop(root: Path, name: str) -> None:
    if name in names(root):
        for path in folder(root).glob("*"):
            if path.name == f"{name}.json" or re.fullmatch(re.escape(name) + r"_\d+\.\w+", path.name):
                path.unlink(missing_ok=True)


def use(root: Path, name: str, state):
    """A foto aberta com o modelo por cima. O texto que a pessoa escreveu fica no lugar do de exemplo."""
    data = json.loads((folder(root) / f"{name}.json").read_text(encoding="utf-8"))
    edits, text, border = (_made(kind, data[key]) for kind, key in ((Edits, "ajustes"), (Text, "texto"), (Border, "borda")))
    stickers = []
    for item in data["figurinhas"]:
        if item["kind"] == "imagem":
            item["content"] = str(folder(root) / Path(item["content"]).name)
            if not picture_ok(item["content"]):
                continue
        stickers.append(_made(Sticker, item))
    if edits.filter not in FILTERS:  # filtro da pessoa que foi apagado
        edits = replace(edits, filter="Original")
    now = state.edits
    ratio = edits.ratio if edits.ratio in POSTS and now.ratio == "original" else now.ratio
    edits = replace(edits, ratio=ratio, **{key: getattr(now, key) for key in OWN})
    written = state.text.content.strip()
    if written and text.content.strip():
        text = replace(text, content=state.text.content)
    hidden = tuple(item for item in state.stickers if item.kind == "esconder")
    return replace(state, edits=edits, text=text if text.content.strip() else state.text, border=border,
                   stickers=(*hidden, *stickers) if stickers else state.stickers)
