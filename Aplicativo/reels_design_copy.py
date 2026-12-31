"""Faz um modelo parecido com uma imagem de exemplo (link ou arquivo): cores, lugar da foto, textos e letras.

As medidas ficam em Filtros/Artes/<nome>.json. O desenho do exemplo fica ao lado, em .jpg, para a foto da pessoa entrar no lugar
das fotos dele (``lugares``, achados por reels_design_places). Sem lugar de foto, a foto da pessoa vira o fundo; ela pode trocar.
"""
from __future__ import annotations

from dataclasses import replace
from functools import lru_cache
import hashlib
import io
import json
import os
from pathlib import Path
import re

import numpy as np
from PIL import Image, ImageFilter

import reels_design_places
import reels_font_find as finder
from reels_designs import BLANK, DESIGNS, SHAPES, Design, find, light

MOST_TEXTS = 6
UNSURE = .45  # abaixo disso a leitura costuma ser letra manuscrita lida errado
UNREAD = "Seu texto"
KIND, MINE = "Copiados", "Meus"


def folder(root: Path) -> Path:
    return Path(root) / "Filtros" / "Artes"


def names(root: Path) -> list[str]:
    try:
        return sorted((path.stem for path in folder(root).glob("*.json")), key=str.casefold)
    except OSError:
        return []


def _hex(color) -> str:
    return "#%02x%02x%02x" % tuple(int(min(255, max(0, value))) for value in color)


def _lines(words) -> list[dict]:
    """Junta as palavras de cada linha; linhas vizinhas do mesmo tamanho e alinhadas viram um texto só."""
    rows = {}
    for word in words:
        rows.setdefault(word.line, []).append(word)
    made = []
    for row in rows.values():
        text = " ".join(word.text for word in row)
        if len(re.sub(r"\W", "", text)) < 2:
            continue
        box = [min(word.box[0] for word in row), min(word.box[1] for word in row), max(word.box[2] for word in row), max(word.box[3] for word in row)]
        made.append({"text": text, "box": box, "high": box[3] - box[1], "words": row, "rows": 1})
    made.sort(key=lambda item: item["box"][1])
    joined = []
    for item in made:
        last = joined[-1] if joined else None
        near = last and 0 <= item["box"][1] - last["box"][3] < item["high"] * .8 and .75 < item["high"] / last["high"] < 1.33
        same = near and (abs(item["box"][0] - last["box"][0]) < item["high"] or abs(sum(item["box"][::2]) - sum(last["box"][::2])) < item["high"] * 2)
        if same:
            box = last["box"]
            last.update(text=last["text"] + "\n" + item["text"], rows=last["rows"] + 1, words=last["words"] + item["words"],
                        box=[min(box[0], item["box"][0]), box[1], max(box[2], item["box"][2]), item["box"][3]])
        else:
            joined.append(item)
    return joined


def _parts(mask: np.ndarray) -> list[tuple[int, list[int]]]:
    """Manchas ligadas da máscara: (tamanho, caixa), da maior para a menor."""
    left, found = mask.copy(), []
    for top, start in zip(*np.where(mask)):
        if not left[top, start]:
            continue
        left[top, start], line, count, box = False, [(top, start)], 0, [start, top, start, top]
        while line:
            row, column = line.pop()
            count += 1
            box = [min(box[0], column), min(box[1], row), max(box[2], column), max(box[3], row)]
            for y, x in ((row - 1, column), (row + 1, column), (row, column - 1), (row, column + 1)):
                if 0 <= y < left.shape[0] and 0 <= x < left.shape[1] and left[y, x]:
                    left[y, x] = False
                    line.append((y, x))
        found.append((count, [box[0], box[1], box[2] + 1, box[3] + 1]))
    return sorted(found, reverse=True)


def _photo_place(image: Image.Image, texts) -> tuple[list[float], tuple]:
    """(caixa da foto em frações, cor do fundo). Com fundo liso, a foto é a maior parte cheia de detalhes; texto numa
    parte pequena e lisa está num botão ou etiqueta, que entra em ``fundo`` do texto."""
    small = image.convert("RGB").resize((160, max(20, round(160 * image.height / image.width))), Image.Resampling.BOX)
    pixels = np.asarray(small, dtype=np.int16)
    border = np.concatenate([pixels[:3].reshape(-1, 3), pixels[-3:].reshape(-1, 3), pixels[:, :3].reshape(-1, 3), pixels[:, -3:].reshape(-1, 3)])
    keys, amount = np.unique(border // 12, axis=0, return_counts=True)
    main = keys[amount.argmax()]
    back = np.median(border[(border // 12 == main).all(axis=1)], axis=0)
    around = np.zeros(pixels.shape[:2], dtype=bool)  # a cor em volta dos textos diz qual é o fundo do desenho
    for item in texts:
        left, top, right, down = (round(value * size) for value, size in zip(item["box"], (small.width / image.width, small.height / image.height) * 2))
        around[max(0, top - 3):down + 4, max(0, left - 3):right + 4] = True
        around[max(0, top - 1):down + 2, max(0, left - 1):right + 2] = False
    ring = pixels[around]
    written = False
    if len(ring) > 30:
        keys, amount = np.unique(ring // 12, axis=0, return_counts=True)
        same = np.median(ring[(ring // 12 == keys[amount.argmax()]).all(axis=1)], axis=0)
        if amount.max() > len(ring) * .3 and (np.abs(pixels - same).max(axis=2) < 20).mean() > .12:
            back, written = same, True
    flat = np.abs(pixels - back).max(axis=2) < 20
    if not written and (np.abs(border - back).max(axis=1) < 20).mean() < .45 or flat.mean() < .15:
        return [0, 0, 1, 1], tuple(back)
    full = ~flat
    parts = [(count, box) for count, box in _parts(full) if count > flat.size * .004]
    for item in texts:  # o texto não é a foto
        left, top, right, down = (round(value * size) for value, size in zip(item["box"], (small.width / image.width, small.height / image.height) * 2))
        full[max(0, top - 1):down + 2, max(0, left - 1):right + 2] = False
    full = np.asarray(Image.fromarray(full.astype(np.uint8) * 255).filter(ImageFilter.MedianFilter(5))) > 0
    size, scale = (small.width, small.height) * 2, (small.width / image.width, small.height / image.height) * 2
    main = _parts(full)
    if not main or main[0][0] < flat.size * .04:
        return [0, 0, 1, 1], tuple(back)
    big = main[0][1]
    for item in texts:
        left, top, right, down = (value * by for value, by in zip(item["box"], scale))
        for count, box in parts:
            if box[0] - 1 <= left and box[1] - 1 <= top and right <= box[2] + 1 and down <= box[3] + 1 and (box[3] - box[1]) < (down - top) * 5 and \
                    count > (box[2] - box[0]) * (box[3] - box[1]) * .55 and not (big[0] <= (left + right) / 2 <= big[2] and big[1] <= (top + down) / 2 <= big[3]):
                area = pixels[box[1]:box[3], box[0]:box[2]].reshape(-1, 3)
                keys, amount = np.unique(area // 12, axis=0, return_counts=True)
                item["plate"] = [round(value / by, 4) for value, by in zip(box, size)]
                item["plate_color"] = _hex(np.median(area[(area // 12 == keys[amount.argmax()]).all(axis=1)], axis=0))
                break
    box = [value / by for value, by in zip(big, size)]
    if (box[2] - box[0]) * (box[3] - box[1]) > .9:
        box = [0, 0, 1, 1]
    return [round(float(value), 3) for value in box], tuple(back)


def _around(image: Image.Image, box) -> str | None:
    """Cor lisa em volta do texto (cartão, balão, círculo), ou None quando em volta há foto ou enfeite."""
    left, top, right, down = (round(value) for value in box)
    wide = max(4, (down - top) // 6)
    area = np.asarray(image.crop((max(0, left - wide), max(0, top - wide), min(image.width, right + wide), min(image.height, down + wide))), dtype=np.int16)
    ring = np.concatenate([area[:wide // 2 + 1].reshape(-1, 3), area[-(wide // 2 + 1):].reshape(-1, 3),
                           area[:, :wide // 2 + 1].reshape(-1, 3), area[:, -(wide // 2 + 1):].reshape(-1, 3)])
    main = np.median(ring, axis=0)
    return _hex(main) if (np.abs(ring - main).max(axis=1) < 24).mean() > .85 else None


def _visible(image: Image.Image, box, color):
    """A cor lida às vezes é a do fundo: se quase não aparece sobre o exemplo, vira branco ou preto."""
    area = np.asarray(image.crop(tuple(round(value) for value in box)), dtype=np.float32).reshape(-1, 3)
    behind = light(_hex(np.median(area, axis=0)))
    return color if abs(light(_hex(color)) - behind) > .25 else (255, 255, 255) if behind < .55 else (16, 16, 20)


def study(root: Path, image: Image.Image, report=lambda text: None, progress=lambda value: None) -> dict:
    """Mede a imagem de exemplo. Baixa as letras parecidas que faltarem; sem internet usa uma do app."""
    image = image.convert("RGB")
    if max(image.size) > 2000:
        image.thumbnail((2000, 2000), Image.Resampling.LANCZOS)
    report("Lendo os textos…")
    try:
        found = _lines(finder.read_words(image))
    except finder.FontError:
        found = []
    texts = sorted((item for item in found if item["high"] / image.height > .012), key=lambda item: -item["high"] * len(item["text"]) ** .3)[:MOST_TEXTS]
    texts.sort(key=lambda item: item["box"][1])
    place, back = _photo_place(image, texts)
    places = reels_design_places.find(image)
    if not places and place != [0, 0, 1, 1]:  # fundo liso com um enfeite só: a foto entra no lugar dele, e o resto do desenho fica
        places = [{"caixa": place, "redonda": False}]
    made, known = [], {}
    for number, item in enumerate(texts):
        report(f"Procurando a letra {number + 1} de {len(texts)}…")
        progress(number / max(1, len(texts)))
        font, color, sure = "Montserrat-800", (255, 255, 255), 0.0
        try:
            color = finder.color_of(image, max(item["words"], key=lambda word: word.box[2] - word.box[0]))
            match = finder.look_for(image, item["words"], 1)[0]
            sure = match.score
            if sure > .45:
                font = known.get(match.name) or finder.download(match, Path(root) / "Filtros" / "Letras")
                known[match.name] = font
        except (finder.FontError, IndexError):
            pass
        text = item["text"]
        if 0 < sure < UNSURE:  # melhor um texto para trocar do que letras sem sentido
            text, font, item["rows"] = UNREAD, "Montserrat-800", 1
        around = _around(image, item["box"])
        color = _visible(image, item["box"], color)
        left, top, right, down = item["box"]
        middle = (left + right) / 2 / image.width
        align = "m" if abs(middle - .5) < .06 else "l" if left / image.width < .5 else "r"
        made.append({"texto": text, **({"volta": around} if around else {}), "caixa": [round(value / size, 4) for value, size in zip((left, top, right, down), image.size * 2)], "linhas": item["rows"],
                     "letra": font, "cor": _hex(color), "lado": align, "certeza": round(sure, 2),
                     **({"fundo": item["plate"], "cor_fundo": item["plate_color"]} if "plate" in item else {})})
    finder.free()
    progress(1)
    # Um "Seu texto" em cima de outro texto só atrapalha (enfeite ou letra de mão lida aos pedaços).
    kept = [item for item in made if item["texto"] != UNREAD]
    for item in (entry for entry in made if entry["texto"] == UNREAD):
        a = item["caixa"]
        if not any(a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3] for b in (other["caixa"] for other in kept)):
            kept.append(item)
    made = sorted(kept, key=lambda item: item["caixa"][1])
    ratio = image.width / image.height
    return {"versao": 1, "formato": min(SHAPES, key=lambda name: abs(np.log(SHAPES[name] / ratio))), "fundo": _hex(back), "foto": place, "textos": made, "lugares": places, "desenho": image}


def keep(root: Path, data: dict) -> str:
    used, number = {name.casefold() for name in names(root)}, 1
    while f"copiado {number}" in used:
        number += 1
    name = f"Copiado {number}"
    if isinstance(data.get("desenho"), Image.Image):
        image, stream = data["desenho"].copy(), io.BytesIO()
        image.thumbnail((1920, 1920), Image.Resampling.LANCZOS)
        image.save(stream, "JPEG", quality=92)
        file = f"desenho {hashlib.sha1(stream.getvalue()).hexdigest()[:12]}.jpg"
        folder(root).mkdir(parents=True, exist_ok=True)
        (folder(root) / file).write_bytes(stream.getvalue())
        data = {**data, "desenho": file}
    _write(root, name, data)
    return name


def _write(root: Path, name: str, data: dict) -> None:
    target = folder(root)
    target.mkdir(parents=True, exist_ok=True)
    partial = target / f".{name}.part"
    partial.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(partial, target / f"{name}.json")


def is_own(root: Path, name: str) -> bool:
    return name in names(root) and load(root, name).get("tipo") == "meu"


def drop(root: Path, name: str) -> None:
    if name in names(root):
        art = _art_of(load(root, name))
        (folder(root) / f"{name}.json").unlink(missing_ok=True)
        if art and not any(_art_of(load(root, other)) == art for other in names(root)):  # outro modelo pode usar o mesmo desenho
            (folder(root) / art).unlink(missing_ok=True)


def _art_of(data: dict) -> str:
    """Nome do arquivo do desenho, só o nome: nunca um caminho."""
    found = data.get("desenho") or (data.get("exemplo") or {}).get("desenho") or ""
    return Path(found).name if isinstance(found, str) else ""


@lru_cache(maxsize=3)
def _picture(path: str) -> Image.Image | None:
    try:
        with Image.open(path) as image:
            return image.convert("RGB")
    except (OSError, ValueError):
        return None


def load(root: Path, name: str) -> dict:
    return json.loads((folder(root) / f"{name}.json").read_text(encoding="utf-8"))


def design(root: Path, name: str) -> Design:
    """Modelo guardado (copiado de um exemplo ou feito pela pessoa), no mesmo jeito dos prontos."""
    data = load(root, name)
    return _own(name, data, folder(root)) if data.get("tipo") == "meu" else _copied(name, data, folder(root))


def _own(name: str, data: dict, home: Path) -> Design:
    """Um modelo que a pessoa mexeu ou começou do zero: o de origem com os textos, cores e lugares dela."""
    base = _copied(name, data["exemplo"], home) if data.get("exemplo") else BLANK if data["origem"] == BLANK.name else find(data["origem"])
    fields = tuple((base.fields[index][0] if index < len(base.fields) else f"Texto {index + 1}", text) for index, text in enumerate(data["textos"]))
    return replace(base, name=name, kind=MINE, fields=fields, colors=(tuple(data["cores"]), *base.colors), tweaks=data["mexidas"],
                   drawn=base.drawn if base.drawn >= 0 else len(base.fields), photos=1 if base.free else base.photos)


def keep_own(root: Path, name: str, base: str, shape: str, texts, colors, tweaks, replace: bool = False) -> str:
    """Guarda o que está na tela como modelo da pessoa. Fotos não entram: o modelo é para usar com outras."""
    name = " ".join(re.sub(r"[^\w &+-]|_", " ", name).split())[:28].strip()
    if not name:
        raise ValueError("Escreva um nome para o modelo.")
    data = {"versao": 1, "tipo": "meu", "origem": base, "formato": shape, "textos": list(texts), "cores": list(colors), "mexidas": tweaks}
    if base in names(root):
        old = load(root, base)
        data.update({"origem": old["origem"], **({"exemplo": old["exemplo"]} if old.get("exemplo") else {})} if old.get("tipo") == "meu" else {"origem": "", "exemplo": old})
    used, made, number = {item.casefold() for item in (*names(root), BLANK.name, *(item.name for item in DESIGNS))}, name, 1
    while made.casefold() in used:
        number += 1
        made = f"{name} {number}"
    made = base if replace else made
    _write(root, made, data)
    return made


def _erase(b, box) -> None:
    """Tapa o texto do desenho com as cores que estão dos dois lados e em cima e embaixo dele."""
    left, top, right, down = max(1, box[0]), max(1, box[1]), min(b.w - 1, box[2]), min(b.h - 1, box[3])
    if right - left < 2 or down - top < 2:
        return
    area = np.asarray(b.image.crop((left - 1, top - 1, right + 1, down + 1)), np.float32)
    tall, wide = down - top, right - left
    x, y = np.linspace(0, 1, wide)[None, :, None], np.linspace(0, 1, tall)[:, None, None]
    smooth = lambda line: np.asarray(Image.fromarray(line.round().astype(np.uint8)[None]).filter(ImageFilter.BoxBlur(max(2, len(line) // 12))), np.float32)[0]
    rows, columns = (smooth(area[1:-1, side]) for side in (0, -1)), (smooth(area[side, 1:-1]) for side in (0, -1))
    (one, two), (up, low) = rows, columns
    across, along = one[:, None] * (1 - x) + two[:, None] * x, up[None] * (1 - y) + low[None] * y
    near_x, near_y = 1 / (np.minimum(x, 1 - x) * wide + 1), 1 / (np.minimum(y, 1 - y) * tall + 1)
    b.image.paste(Image.fromarray(((across * near_x + along * near_y) / (near_x + near_y)).round().astype(np.uint8)), (left, top))


def _over_art(b, art: Image.Image, data: dict) -> None:
    """O desenho original inteiro, com as fotos da pessoa no lugar das dele. Texto só é refeito quando ela muda."""
    texts, scale = data["textos"], min(b.w / art.width, b.h / art.height)
    if max(b.w / art.width, b.h / art.height) / scale < 1.06:  # quase o mesmo formato: preenche
        scale = max(b.w / art.width, b.h / art.height)
    wide, tall = round(art.width * scale), round(art.height * scale)
    left, top = (b.w - wide) // 2, (b.h - tall) // 2
    b.image.paste(art.resize((wide, tall), Image.Resampling.LANCZOS), (left, top))
    at = lambda box, more=0: (round(left + box[0] * wide) - more, round(top + box[1] * tall) - more, round(left + box[2] * wide) + more, round(top + box[3] * tall) + more)
    for index, item in enumerate(data.get("lugares") or [{"caixa": [.2, .3, .8, .7]}]):
        box = at(item["caixa"], max(1, round(b.unit * .25)))
        b.photo(box, index, radius=(box[2] - box[0]) / b.unit / 2 if item.get("redonda") else 0)
    for index, item in enumerate(texts):
        text, box = b.texts[index], at(item["caixa"])
        change = {name: value for name, value in b.tweak(text).items() if value not in (0, None)}
        inside = any(place["caixa"][0] <= (item["caixa"][0] + item["caixa"][2]) / 2 <= place["caixa"][2] and
                     place["caixa"][1] <= (item["caixa"][1] + item["caixa"][3]) / 2 <= place["caixa"][3] for place in data.get("lugares") or ())
        if str(text) == item["texto"] and not change:
            if not inside:
                b.words.setdefault(index, []).append(box)
            continue
        if not inside:
            _erase(b, at(item["caixa"], max(2, round((box[3] - box[1]) / max(1, item["linhas"]) * .16))))
        room = round((box[2] - box[0]) * .12)
        box = {"m": (box[0] - room, box[2] + room), "l": (box[0], box[2] + room * 2), "r": (box[0] - room * 2, box[2])}[item["lado"]]
        b.write(text, (max(0, box[0]), at(item["caixa"])[1], min(b.w, box[1]), at(item["caixa"])[3]), item["letra"], item["cor"], align=item["lado"],
                lines=max(1, item["linhas"]), tight=1.12, most=(at(item["caixa"])[3] - at(item["caixa"])[1]) / max(1, item["linhas"]) / b.unit * 1.15)


def _copied(name: str, data: dict, home: Path) -> Design:
    texts, place, back = data["textos"], [float(value) for value in data["foto"]], data["fundo"]
    whole = place == [0, 0, 1, 1]
    path = home / _art_of(data) if _art_of(data) else None
    has, start = path is not None and path.is_file(), bool(data.get("lugares"))

    def draw(b) -> None:
        if has and b.tweaks.get("arte", {}).get("on", start):
            art = _picture(str(path))
            if art is not None:
                _over_art(b, art, data)
                return
        # Paleta original = as cores do exemplo; nas outras, a letra e o destaque da paleta.
        own = b.back == back
        if whole:
            b.cover()
        else:
            b.photo(b.box(*place))
        for index, item in enumerate(texts):
            left, top, right, down = item["caixa"]
            room = max(.05, (right - left) * .12)
            box = {"m": (left - room, right + room), "l": (left, right + room * 2), "r": (left - room * 2, right)}[item["lado"]]
            color = item["cor"] if own else b.pop if index == 1 else b.ink
            if "fundo" in item:
                plate = b.box(*item["fundo"])
                b.tag(b.texts[index], plate, item["cor_fundo"] if own else b.pop, min(plate[3] - plate[1], b.unit * 8) / b.unit * .35)
                if not own:
                    color = "#111111" if light(b.pop) > .55 else "#ffffff"
            inside = whole or place[1] < (top + down) / 2 < place[3] and place[0] < (left + right) / 2 < place[2]
            # Com a foto da pessoa por baixo, o texto precisa do cartão liso que tinha no exemplo ou de um contorno.
            around = item.get("volta") if inside and "fundo" not in item else None
            if around:
                pad = (down - top) * .12
                plate = b.box(max(0, left - pad), max(0, top - pad * b.w / b.h), min(1, right + pad), min(1, down + pad * b.w / b.h))
                b.tag(b.texts[index], plate, around if own else b.back, 2)
            dark = inside and not around and "fundo" not in item and not light(color) > .5
            b.write(b.texts[index], b.box(max(.01, box[0]), top - .004, min(.99, box[1]), down + .004), item["letra"], color, align=item["lado"],
                    lines=max(1, item["linhas"]), shadow=.35 if inside and light(color) > .5 else 0, tight=1.12,
                    stroke=.07 if dark else 0, edge="#ffffff")

    biggest = max(range(len(texts)), key=lambda index: (texts[index]["caixa"][3] - texts[index]["caixa"][1]) / texts[index]["linhas"], default=-1)
    ink = texts[biggest]["cor"] if texts else "#ffffff"
    pop = next((item["cor"] for item in texts if item["cor"] != ink), ink)
    fields = tuple((f"Texto {index + 1}", item["texto"]) for index, item in enumerate(texts))
    return Design(name, KIND, fields, ((back, ink, pop), ("#101014", "#ffffff", "#ff3b3b"), ("#f3ece0", "#2b2320", "#c8643c")), draw,
                  photos=max(1, len(data.get("lugares") or ())) if has else 1, art=start if has else None)


def shape(root: Path, name: str) -> str:
    try:
        return load(root, name)["formato"]
    except (OSError, ValueError, KeyError):
        return "4:5"
