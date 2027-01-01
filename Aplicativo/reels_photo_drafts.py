"""Guarda a edição de cada foto para continuar outro dia. Fica tudo em ``Projetos/Fotos/<código>``.

As imagens entram com nome novo e o ``projeto.json`` é trocado por último: se a luz cair no meio, vale o anterior.
"""
from __future__ import annotations

from dataclasses import asdict, fields
import json
import os
from pathlib import Path
import shutil
from threading import Lock
import time
import uuid

from PIL import Image

from reels_photo_auto import Plan
from reels_photo_edit import FILTERS, Background, Border, Edits, Light, Text
from reels_stickers import MAX_STICKERS, Sticker, picture_ok

KEEP = 12  # as edições mais recentes que ficam guardadas


def _tuples(value):
    return tuple(_tuples(item) for item in value) if isinstance(value, (list, tuple)) else value


def _made(kind, data: dict):
    """Monta de volta, ignorando o que outra versão do app tenha gravado a mais."""
    known = {item.name for item in fields(kind)}
    return kind(**{name: _tuples(value) for name, value in data.items() if name in known})


def _edits(data: dict) -> Edits:
    data = dict(data)
    lights = tuple(_made(Light, item) for item in data.pop("lights", ()))
    if data.get("other"):
        data["other"] = _edits(data["other"])
    made = _made(Edits, {**data, "lights": lights})
    return made if made.filter in FILTERS else _made(Edits, {**data, "lights": lights, "filter": "Original"})


class Drafts:
    def __init__(self, root: Path):
        self.folder = Path(root) / "Projetos" / "Fotos"
        self.lock = Lock()
        self.written: dict[str, dict[str, tuple]] = {}  # código -> {parte: (imagem, arquivo)} já no disco

    @staticmethod
    def new() -> str:
        return time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]

    def write(self, code: str, source: Path, original: Image.Image, original_cut, state, done: bool) -> None:
        """Pode rodar fora da janela: as imagens do estado nunca são alteradas depois de criadas."""
        with self.lock:
            folder, kept = self.folder / code, dict(self.written.get(code, {}))
            folder.mkdir(parents=True, exist_ok=True)
            first = original_cut or original
            parts = {"original": first, "base": None if state.base is original else state.base,
                     "corte": None if state.cut is original_cut else state.cut, "duvidas": state.doubts}
            names = {}
            for part, image in parts.items():
                if image is None:
                    kept.pop(part, None)
                    continue
                if part not in kept or kept[part][0] is not image:
                    name = f"{part}_{uuid.uuid4().hex[:6]}.png"
                    if part == "original" and original_cut is None and source.suffix.casefold() in {".jpg", ".jpeg"} \
                            and source.is_file():
                        name = name[:-4] + ".jpg"
                        shutil.copyfile(source, folder / name)  # menor e idêntica
                    else:
                        image.save(folder / name, "PNG", compress_level=1)
                    kept[part] = (image, name)
                names[part] = kept[part][1]
            stickers = []
            for item in state.stickers:  # a logo vai junto: o arquivo dela pode sumir
                data = asdict(item)
                if item.kind == "imagem":
                    data["content"] = self._along(folder, Path(item.content))
                stickers.append(data)
            background = asdict(state.background)
            if state.background.picture is not None:
                background["picture"] = self._along(folder, Path(state.background.picture))
            data = {"versao": 1, "foto": str(source), "pronta": done, "imagens": names, "recorte_novo": state.cut is None,
                    "ajustes": asdict(state.edits), "texto": asdict(state.text), "fundo": background,
                    "figurinhas": stickers, "moldura": asdict(state.border), "estilo": state.style, "forca": state.power,
                    "plano": asdict(state.plan) if state.plan else None}
            if not (folder / "mini.jpg").exists():
                small = first.convert("RGB")
                small.thumbnail((96, 96))
                small.save(folder / "mini.jpg", "JPEG", quality=80)
            partial = folder / "projeto.part"
            with open(partial, "w", encoding="utf-8") as output:
                json.dump(data, output, ensure_ascii=False, indent=1)
                output.flush()
                os.fsync(output.fileno())
            os.replace(partial, folder / "projeto.json")
            self.written[code] = kept
            used = {*names.values(), "mini.jpg", "projeto.json", *(item["content"] for item in stickers if item["kind"] == "imagem"),
                    background["picture"]}
            for old in folder.iterdir():
                if old.name not in used and old.is_file():
                    old.unlink(missing_ok=True)
            found = self.list()
            for ready in (False, True):  # as que faltam terminar e as já salvas não tomam o lugar umas das outras
                for old_code, *_rest in [item for item in found if item[4] == ready][KEEP:]:
                    self._drop(old_code)

    @staticmethod
    def _along(folder: Path, path: Path) -> str:
        if path.parent == folder:
            return path.name
        stat = path.stat() if path.is_file() else None
        name = f"extra_{path.stem[:20]}_{stat.st_size if stat else 0}{path.suffix}"
        if stat is not None and not (folder / name).exists():
            shutil.copyfile(path, folder / name)
        return name

    def read(self, code: str, make_state, read_with_alpha):
        """Devolve (foto, original, recorte original, estado, pronta)."""
        with self.lock:
            folder = self.folder / code
            data = json.loads((folder / "projeto.json").read_text(encoding="utf-8"))
            names = data["imagens"]
            original, original_cut = read_with_alpha(folder / names["original"])

            def image(part: str, mode: str):
                with Image.open(folder / names[part]) as opened:
                    return opened.convert(mode)

            base = image("base", "RGB") if "base" in names else original
            cut = image("corte", "RGBA") if "corte" in names else None if data.get("recorte_novo") else original_cut
            doubts = image("duvidas", "L") if "duvidas" in names else None
            stickers = []
            for item in data.get("figurinhas", ())[:MAX_STICKERS]:
                if item.get("kind") == "imagem":
                    item["content"] = str(folder / item["content"])
                    if not picture_ok(item["content"]):
                        continue
                stickers.append(_made(Sticker, item))
            back = dict(data["fundo"])
            if back.get("picture"):
                back["picture"] = folder / back["picture"]
                if not picture_ok(back["picture"]):
                    back.update(kind="", picture=None)
            plan = data.get("plano")
            if plan:
                plan = _made(Plan, {**plan, "edits": _edits(plan["edits"])})
            state = make_state(base, _edits(data["ajustes"]), _made(Text, data["texto"]), _made(Background, back), cut, doubts,
                               plan or None, data["estilo"], data["forca"], tuple(stickers), _made(Border, data["moldura"]))
            self.written[code] = {part: (value, names[part]) for part, value in
                                  (("original", original_cut or original), ("base", base), ("corte", cut), ("duvidas", doubts))
                                  if part in names}
            return Path(data["foto"]), original, original_cut, state, bool(data["pronta"])

    def list(self) -> list[tuple[str, str, float, Path, bool]]:
        """(código, nome da foto, quando, miniatura, já salva), da mais nova para a mais velha."""
        found = []
        try:
            folders = list(self.folder.iterdir())
        except OSError:
            return []
        for folder in folders:
            file = folder / "projeto.json"
            try:
                data = json.loads(file.read_text(encoding="utf-8"))
                found.append((folder.name, Path(data["foto"]).name, file.stat().st_mtime, folder / "mini.jpg", bool(data.get("pronta"))))
            except (OSError, ValueError, KeyError, TypeError):
                continue
        return sorted(found, key=lambda item: item[2], reverse=True)

    def _drop(self, code: str) -> None:
        target = self.folder / code
        if code and target.parent == self.folder and (target / "projeto.json").is_file():
            shutil.rmtree(target, ignore_errors=True)
        self.written.pop(code, None)

    def drop(self, code: str) -> None:
        with self.lock:
            self._drop(code)
