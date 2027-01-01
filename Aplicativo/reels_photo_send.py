"""Mandar uma foto em edição para outra pessoa, num .psd com camadas. Sem tela.

No fim do .psd vai também a edição inteira do Reels Studio (um zip, que os outros programas ignoram): aqui a foto abre para
continuar de onde parou. Se outro programa salvar o arquivo de novo, essa parte some e vale a imagem que ele salvou.
"""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import re
import shutil
import zipfile

from PIL import Image, ImageChops, ImageOps

import reels_names
import reels_photo_edit as engine
from reels_photo_drafts import Drafts
from reels_psd import Layer, write
from reels_stickers import put

MARK = "reels-studio.json"  # diz que o zip é nosso
LIMIT, MOST = 400 << 20, 80  # tamanho aberto e quantidade de arquivos
IMAGES = {".png", ".jpg", ".jpeg", ".webp"}


class SendError(ValueError):
    pass


# ---------------------------------------------------------------- mandar
def _changed(before: Image.Image, after: Image.Image) -> Layer | None:
    """Só o que mudou de uma imagem para a outra (borrão ou quadriculado de esconder)."""
    where = ImageChops.difference(before.convert("RGB"), after.convert("RGB")).convert("L").point(lambda value: 255 if value else 0)
    box = where.getbbox()
    if box is None:
        return None
    made = after.convert("RGBA").crop(box)
    made.putalpha(where.crop(box))
    return Layer("", made, box[0], box[1])


def _alone(name: str, picture: Image.Image) -> Layer | None:
    box = picture.getchannel("A").getbbox()
    return Layer(name, picture.crop(box), box[0], box[1]) if box else None


def layers(original: Image.Image, state, source: Image.Image, person, lit) -> tuple[Image.Image, list[Layer]]:
    """(imagem pronta, camadas). ``source``: a foto com o fundo escolhido. ``lit(imagem)`` aplica os pontos de luz."""
    made = engine.render(lit(source), state.edits, exact=True, border=state.border, person=person)
    size = made.size
    before = engine.frame(original, state.edits).convert("RGBA")
    before = before if before.size == size else before.resize(size, Image.Resampling.LANCZOS)
    found = [Layer("Original (antes)", before, shown=False), Layer("Foto editada", made.convert("RGBA"))]
    if state.cut is not None and state.background.kind != "transparente":
        cut = engine.render(lit(state.cut), state.edits, exact=True, person=person)
        cut = cut if cut.size == size else cut.resize(size, Image.Resampling.LANCZOS)
        found.append(Layer("Pessoa sem fundo", cut.convert("RGBA"), shown=False))
    for number, item in enumerate(sorted((item for item in state.stickers if item.shown), key=lambda item: item.kind != "esconder"), 1):  # como no desenho: primeiro esconde
        name = f"Figura {number}"
        if item.kind == "esconder":
            after = put(made, (item,))
            one = _changed(made, after)
            one = one and Layer(f"Esconder {number}", one.picture, one.left, one.top)
            made = after
        else:
            one = _alone(name, put(Image.new("RGBA", size), (item,)))
            made = put(made, (item,))
        if one:
            found.append(one)
    if state.text.content.strip():
        one = _alone("Texto: " + " ".join(state.text.content.split())[:40], engine.write_text(Image.new("RGBA", size), state.text))
        if one:
            found.append(one)
        made = engine.write_text(made, state.text)
    return made, found


def _clean(path: Path) -> tuple[str, bytes]:
    """A imagem sem os dados escondidos da câmera (lugar, aparelho, data). Devolve (nome, conteúdo)."""
    with Image.open(path) as opened:
        hidden = {"exif", "xmp", "XML:com.adobe.xmp", "comment", "photoshop"} & set(opened.info) or len(opened.getexif())
        if not hidden and path.suffix.casefold() in IMAGES:
            return path.name, path.read_bytes()
        made, box = ImageOps.exif_transpose(opened), io.BytesIO()
        profile = opened.info.get("icc_profile")
        clear = "A" in made.getbands() or "transparency" in opened.info
        made = made.convert("RGBA" if clear else "RGB")
        made.info = {}
        if clear:
            made.save(box, "PNG", compress_level=1, icc_profile=profile)
        else:
            made.save(box, "JPEG", quality=96, subsampling=0, icc_profile=profile)
        return path.stem + (".png" if clear else ".jpg"), box.getvalue()


def _filters(data: dict) -> set[str]:
    edits = data["ajustes"]
    return {part["filter"] for part in (edits, edits.get("other") or {}) if part.get("filter") and part["filter"] not in engine.BUILT_IN}


def attach(path: Path, drafts: Drafts, code: str, note: str = "") -> None:
    """Põe a edição guardada em ``code`` no fim do .psd."""
    with drafts.lock:
        folder = drafts.folder / code
        data, names = json.loads((folder / "projeto.json").read_text(encoding="utf-8")), {}
        with zipfile.ZipFile(path, "a", zipfile.ZIP_STORED) as out:
            out.writestr(MARK, json.dumps({"formato": 1, "recado": note[:500]}, ensure_ascii=False))

            def along(name: str) -> str:
                if name not in names:
                    names[name], content = _clean(folder / name)
                    out.writestr("foto/" + names[name], content)
                return names[name]

            data["foto"] = Path(data["foto"]).name  # só o nome: nunca a pasta do computador
            data["imagens"] = {part: along(name) for part, name in data["imagens"].items()}
            kept = []
            for item in data["figurinhas"]:
                if item["kind"] == "imagem":
                    if not (folder / item["content"]).is_file():
                        continue
                    item["content"] = along(item["content"])
                kept.append(item)
            data["figurinhas"] = kept
            if data["fundo"].get("picture"):
                data["fundo"]["picture"] = along(data["fundo"]["picture"])
            for name in _filters(data):
                if (engine.MINE / f"{name}.cube").is_file():
                    out.write(engine.MINE / f"{name}.cube", f"filtros/{name}.cube", zipfile.ZIP_DEFLATED)
            out.writestr("foto/projeto.json", json.dumps(data, ensure_ascii=False))
            if (folder / "mini.jpg").is_file():
                out.write(folder / "mini.jpg", "foto/mini.jpg")


def send(folder: Path, drafts: Drafts, code: str, note: str, size_layers: tuple[Image.Image, list[Layer]]) -> Path:
    """O .psd pronto, com nome livre na pasta."""
    whole, found = size_layers
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{reels_names.next_stem(folder, 'Foto editável')}.psd"
    partial = target.with_name(target.name + ".parcial")
    if whole.mode == "RGBA":
        white = Image.new("RGB", whole.size, "white")
        white.paste(whole, mask=whole.getchannel("A"))
        whole = white
    try:
        write(partial, whole.size, found, whole)
        attach(partial, drafts, code, note)
        os.replace(partial, target)
    finally:
        partial.unlink(missing_ok=True)
    return target


# ---------------------------------------------------------------- receber
def has_edit(path: Path) -> bool:
    """Este .psd saiu do Reels Studio e ainda tem a edição dentro?"""
    try:
        with zipfile.ZipFile(path) as pack:
            return MARK in pack.namelist()
    except (OSError, zipfile.BadZipFile):
        return False


def receive(path: Path, drafts: Drafts) -> tuple[str, str]:
    """Guarda a edição que veio no .psd entre as da pessoa e devolve (código, recado). Nada sai da pasta desta edição."""
    wrong = SendError("Este arquivo está incompleto ou estragado. Peça para mandarem de novo.")
    code = drafts.new()
    folder = drafts.folder / code
    try:
        with zipfile.ZipFile(path) as pack:
            items = [item for item in pack.infolist() if not item.is_dir()]
            if len(items) > MOST or sum(item.file_size for item in items) > LIMIT:
                raise wrong
            files, tables = {}, {}
            note = str(json.loads(pack.read(MARK)).get("recado") or "")[:500]
            for item in items:
                place, _slash, name = item.filename.partition("/")
                if not name or re.search(r'[<>:"/\\|?*\x00-\x1f]', name) or name.strip(" .") != name:
                    continue
                if place == "foto" and (Path(name).suffix.casefold() in IMAGES or name == "projeto.json"):
                    files[name] = item
                elif place == "filtros" and name.endswith(".cube") and item.file_size < 20 << 20:
                    tables[name[:-5]] = item
            data = json.loads(pack.read(files.pop("projeto.json")).decode("utf-8"))
            wanted = list(data["imagens"].values())
            data["figurinhas"] = [item for item in data.get("figurinhas", ()) if item.get("kind") != "imagem" or item.get("content") in files]
            if data["fundo"].get("picture") and data["fundo"]["picture"] not in files:
                data["fundo"].update(kind="", picture=None)
            if "original" not in data["imagens"] or not all(name in files for name in wanted):
                raise wrong
            # Caminho que não existe aqui: vale a cópia guardada, nunca uma foto daqui com o mesmo nome.
            data["foto"] = str(folder / Path(str(data["foto"]).replace("\\", "/")).name)
            if (folder / Path(data["foto"]).name).name in files:
                data["foto"] = str(folder / f"Recebida {Path(data['foto']).name}")
            data["pronta"] = False
            folder.mkdir(parents=True)
            for name, item in files.items():
                with pack.open(item) as source, open(folder / name, "xb") as out:
                    shutil.copyfileobj(source, out)
            for name in _filters(data) & set(tables):
                called = bring_filter(name, pack.read(tables[name]))
                for part in (data["ajustes"], data["ajustes"].get("other") or {}):
                    if part.get("filter") == name:
                        part["filter"] = called
            (folder / "projeto.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        return code, note
    except SendError:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError, zipfile.BadZipFile, NotImplementedError, RuntimeError) as error:
        shutil.rmtree(folder, ignore_errors=True)
        raise wrong from error


def bring_filter(name: str, content: bytes) -> str:
    """O filtro que a outra pessoa criou entra nos desta; devolve o nome. Com nome repetido e cores diferentes, entra com outro."""
    target, called = engine.MINE / f"{name}.cube", name
    if target.is_file() and target.read_bytes() != content:
        called = f"{name} recebido"
        target = engine.MINE / f"{called}.cube"
    if not target.is_file():
        engine.MINE.mkdir(exist_ok=True)
        target.write_bytes(content)
        engine.load_mine(engine.MINE)
        if called not in engine.FILTERS:  # não era um filtro de verdade
            target.unlink(missing_ok=True)
            return "Original"
    return called


def flat(path: Path, most: int = 4096) -> Image.Image:
    """A imagem de um .psd de qualquer programa, sem as camadas."""
    try:
        with Image.open(path, formats=["PSD"]) as opened:
            if opened.width * opened.height > 85_000_000:
                raise SendError("Essa imagem é grande demais.")
            made = opened.convert("RGB")
            made.thumbnail((most, most), Image.Resampling.LANCZOS)
            return made
    except SendError:
        raise
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as error:
        raise SendError("Não consegui abrir este PSD. No programa onde ele foi feito, salve como PNG e abra aqui.") from error



# ---------------------------------------------------------------- camadas de outros programas
def split(path: Path, folder: Path, most: int, edge: int = 4096) -> tuple[Image.Image, list, bool]:
    """(foto de baixo, figuras, ficou igual?). As camadas de cima viram figuras soltas, gravadas em ``folder``."""
    import math
    from reels_psd import read
    from reels_stickers import Sticker

    whole = flat(path, edge)
    size, found = read(path)
    if len(found) < 2:
        return whole, [], True
    scale, size, ready = whole.width / size[0], whole.size, []
    for item in found:
        picture, left, top = item.picture, item.left, item.top
        if scale != 1:
            picture = picture.resize((max(1, round(picture.width * scale)), max(1, round(picture.height * scale))), Image.Resampling.LANCZOS)
            left, top = round(left * scale), round(top * scale)
        part = picture.crop((max(0, -left), max(0, -top), min(picture.width, size[0] - left), min(picture.height, size[1] - top)))             if left < size[0] and top < size[1] and left + picture.width > 0 and top + picture.height > 0 else None
        box = part.getchannel("A").getbbox() if part else None
        if box:
            ready.append((part.crop(box), max(0, left) + box[0], max(0, top) + box[1]))
    base, under = Image.new("RGBA", size, "white"), max(1, len(ready) - most)
    for part, left, top in ready[:under]:
        base.alpha_composite(part, (left, top))
    base, stickers, small = base.convert("RGB"), [], min(size)
    for number, (part, left, top) in enumerate(ready[under:], 1):
        percent = max(5, math.ceil(max(part.width, part.height / 3) * 100 / small))
        side = max(12, round(small * percent / 100))
        while side < part.width or side * 3 < part.height:
            percent += 1
            side = max(12, round(small * percent / 100))
        whole_part = Image.new("RGBA", (side, part.height), (0, 0, 0, 0))  # folga dos lados: a figura sai sem esticar
        whole_part.paste(part, ((side - part.width) // 2, 0))
        name = folder / f"camada{number}.png"
        whole_part.save(name, compress_level=1)
        stickers.append(Sticker("imagem", x=(left - (side - part.width) // 2 + side / 2) / size[0], y=(top + part.height / 2) / size[1],
                                size=percent, content=str(name)))
    import numpy as np
    made = np.asarray(put(base, stickers).convert("RGB"), dtype=np.int16)
    return base, stickers, float(np.abs(made - np.asarray(whole, dtype=np.int16)).mean()) < 2.5
