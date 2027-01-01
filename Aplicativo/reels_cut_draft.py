"""Continuar depois: o trabalho do "Cortar vídeo" guardado sozinho em Projetos/Cortes. Sem janela.

Um arquivo ``<nome>.json`` por vídeo, gravado de forma atômica (ou o antigo inteiro, ou o novo inteiro).
A narração gravada é copiada para junto dele.
"""

from __future__ import annotations

from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import time

import reels_cut
import reels_cut_extra as extra
import reels_cut_fx as fx
import reels_cut_inset as inset
import reels_cut_motion as motion
import reels_photo_edit
import reels_cut_layers as layers
import reels_prefs
import reels_stickers as stickers

VERSION = 1
SHOWN = 5
KEEP = 12  # vídeos já salvos que continuam guardados


def folder(root: Path) -> Path:
    return Path(root) / "Projetos" / "Cortes"


def path_for(root: Path, video: Path) -> Path:
    """O rascunho deste vídeo (o primeiro da lista, quando há vídeos juntados)."""
    full = os.path.normcase(os.path.abspath(video))
    return folder(root) / f"{Path(video).stem[:60]}-{hashlib.sha1(full.encode('utf-8')).hexdigest()[:8]}.json"


def stamp(video: Path) -> dict:
    info = Path(video).stat()
    return {"path": str(Path(video).resolve()), "size": info.st_size, "mtime": info.st_mtime}


def pack_look(look: reels_cut.Look) -> dict:
    """Os ajustes em JSON; os vídeos juntados ficam na lista de vídeos, não aqui."""
    data = {name: getattr(look, name) for name in ("speed", "ratio", "fit", "turns", "flip", "volume", "filter",
                                                   "fade", "clean", "join_fit", "transition", "zoom", "steady", "censor_sound", "censor_mask",
                                                   "voice_effect", "size")}
    data["pan"], data["area"] = list(look.pan), list(look.area)
    data["tone"] = [list(item) for item in look.tone]
    for name in ("heard", "speeds", "holds", "zoom_points", "zoom_centers"):
        data[name] = [list(item) if isinstance(item, tuple) else item for item in getattr(look, name)]
    data["insets"] = [asdict(item) for item in look.insets]
    for name in ("moves", "imagefx", "backwards"):
        data[name] = [list(item) for item in getattr(look, name)]
    data["censor"] = [list(item) for item in look.censor]
    data["chroma"] = asdict(look.chroma) if look.chroma else None
    data["effects"] = [dict(asdict(item), path=str(item.path)) for item in look.effects]
    data["speeches"] = [dict(asdict(item), path=str(item.path)) for item in look.speeches]
    data["texts"] = [asdict(item) for item in look.texts]
    data["music"] = dict(asdict(look.music), path=str(look.music.path)) if look.music else None
    data["voice"] = look.voice.volume if look.voice else None
    data["stickers"] = [asdict(item) for item in look.stickers]
    data["captions"] = [[p.start, p.end, p.text, [list(w) for w in p.words]] for p in look.captions]
    data["caption_style"] = asdict(look.caption_style)
    return data


def unpack(data: dict) -> dict:
    """Do JSON de volta aos objetos; o que não der para ler fica no padrão."""
    result = dict(data)
    if result.get("filter", "Original") not in reels_photo_edit.FILTERS:  # o filtro foi apagado
        result["filter"] = "Original"
    def path_of(value) -> tuple:
        return (value[0], value[1], tuple(tuple(point) for point in value[2])) if value else ()

    result["texts"] = [extra.Title(**dict(item, follow=path_of(item.get("follow")))) for item in data.get("texts", [])][:extra.MAX_TEXTS]
    result["stickers"] = [motion.Mark(**dict(item, follow=path_of(item.get("follow")))) if {"enter", "leave", "follow"} & set(item)
                          else stickers.Sticker(**item) for item in data.get("stickers", [])][:stickers.MAX_STICKERS]
    result["insets"] = tuple(inset.Inset(**item) for item in data.get("insets", []))[:inset.MOST]
    result["captions"] = [layers.Phrase(a, b, text, tuple(tuple(w) for w in words))
                          for a, b, text, words in data.get("captions", [])]
    result["caption_style"] = layers.Style(**data.get("caption_style", {}))
    for name in ("heard", "speeds", "holds", "zoom_centers"):
        result[name] = tuple(tuple(item) for item in data.get(name, []))
    result["moves"] = tuple((a, b, tuple(first), tuple(last)) for a, b, first, last in data.get("moves", []))
    for name in ("imagefx", "backwards"):
        result[name] = tuple(tuple(item) for item in data.get(name, []))
    result["censor"] = tuple(tuple(item) for item in data.get("censor", []))
    result["zoom_points"] = tuple(data.get("zoom_points", []))
    result["area"] = tuple(data.get("area", ()))
    result["tone"] = tuple((name, int(value)) for name, value in data.get("tone", []))
    result["pan"] = tuple(data.get("pan", (0.5, 0.5)))
    result["chroma"] = fx.Chroma(**data["chroma"]) if data.get("chroma") else None
    result["effects"] = tuple(extra.Effect(**dict(item, path=Path(item["path"]))) for item in data.get("effects", []))
    result["speeches"] = tuple(extra.Speech(**dict(item, path=Path(item["path"]))) for item in data.get("speeches", []))
    music = data.get("music")
    result["music"] = extra.Music(**dict(music, path=Path(music["path"]))) if music else None
    return result


def save(root: Path, videos, state: dict, voice: Path | None = None, thumb=None) -> Path:
    """``videos``: os arquivos, na ordem. ``state``: tudo o que a tela precisa para voltar.

    As falas prontas em ``state["look"]["speeches"]`` são copiadas para junto do rascunho.
    """
    target = path_for(root, videos[0])
    target.parent.mkdir(parents=True, exist_ok=True)
    sound = target.with_suffix(".voz.wav")
    if voice is not None:
        if not sound.is_file() or sound.stat().st_size != voice.stat().st_size \
                or sound.stat().st_mtime < voice.stat().st_mtime:
            partial = target.with_suffix(".voz.tmp")
            shutil.copyfile(voice, partial)
            os.replace(partial, sound)
    kept = set()
    for item in [*state["look"].get("speeches", []), *state["look"].get("effects", [])]:
        origin = Path(item["path"])
        if origin.parent.name == "sons":  # os sons do programa continuam no lugar
            continue
        name = f"{target.stem}.fala-{hashlib.sha1(origin.parent.name.encode() + origin.name.encode()).hexdigest()[:8]}.wav"
        copy = target.parent / name
        if origin != copy and origin.is_file() and not copy.is_file():
            shutil.copyfile(origin, copy.with_suffix(".tmp"))
            os.replace(copy.with_suffix(".tmp"), copy)
        item["copy"] = name
        kept.add(name)
    for old in target.parent.glob(f"{target.stem}.fala-*.wav"):
        if old.name not in kept:
            old.unlink(missing_ok=True)
    if thumb is not None:
        picture = thumb.convert("RGB")
        picture.thumbnail((192, 192))
        partial = target.with_suffix(".mini.tmp")
        picture.save(partial, "JPEG", quality=80)
        os.replace(partial, thumbnail_of(target))
    data = dict(state, versao=VERSION, quando=time.time(), videos=[stamp(video) for video in videos])
    handle, partial = tempfile.mkstemp(prefix="rascunho_", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(data, out, ensure_ascii=False)
            out.flush()
            os.fsync(out.fileno())
        os.replace(partial, target)
    finally:
        Path(partial).unlink(missing_ok=True)
    if voice is None:
        sound.unlink(missing_ok=True)
    return target


def load(target: Path) -> dict | None:
    try:
        data = json.loads(Path(target).read_text(encoding="utf-8"))
        if data["versao"] != VERSION or not data["videos"] or not all("path" in item for item in data["videos"]):
            return None
        return data
    except (OSError, ValueError, KeyError, TypeError):
        return None


def same_video(target: Path, video: Path) -> None:
    """O app mudou só o som deste vídeo: os cortes guardados continuam valendo."""
    data = load(target)
    if data is not None:
        data["videos"] = [stamp(video)]
        partial = Path(target).with_suffix(".tmp")
        partial.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(partial, target)


def finish(target: Path) -> None:
    """O vídeo foi salvo: sai do "Continuar", mas fica guardado para mexer de novo. Ficam os KEEP mais novos."""
    data = load(target)
    if data is None:
        return
    partial = Path(target).with_suffix(".tmp")
    partial.write_text(json.dumps(dict(data, pronto=True, quando=time.time()), ensure_ascii=False), encoding="utf-8")
    os.replace(partial, target)
    for old, _data in newest(Path(target).parent.parent.parent, 10_000, done=True)[KEEP:]:
        delete(old)


def voice_of(target: Path) -> Path:
    return Path(target).with_suffix(".voz.wav")


def thumbnail_of(target: Path) -> Path:
    return Path(target).with_suffix(".mini.jpg")


def listing(root: Path, amount: int = SHOWN) -> list[dict]:
    """Para a tela inicial, sem abrir janela: código, nome, quando (segundos) e miniatura (ou None)."""
    light = reels_prefs.light(root)
    result = []
    for target, data in newest(root, amount):
        mini = thumbnail_of(target)
        result.append({"code": target.stem, "name": Path(data["videos"][0]["path"]).name,
                       "when": data.get("quando", 0.0),
                       "thumbnail": mini if not light and mini.is_file() else None})
    return result


def from_code(root: Path, code: str) -> Path | None:
    target = folder(root) / f"{Path(code).name}.json"
    return target if target.is_file() else None


def delete(target: Path) -> None:
    for item in (Path(target), voice_of(target), thumbnail_of(target),
                 *Path(target).parent.glob(f"{Path(target).stem}.fala-*.wav")):
        try:
            item.unlink(missing_ok=True)
        except OSError:
            pass


def newest(root: Path, amount: int = SHOWN, done: bool = False) -> list[tuple[Path, dict]]:
    """``done``: os já salvos, em vez dos que faltam terminar."""
    try:
        found = sorted(folder(root).glob("*.json"), key=lambda item: item.stat().st_mtime, reverse=True)
    except OSError:
        return []
    result = []
    for target in found:
        data = load(target)
        if data and bool(data.get("pronto")) == done:
            result.append((target, data))
            if len(result) == amount:
                break
    return result


def problems(data: dict) -> tuple[list[str], list[str]]:
    """(vídeos que sumiram, vídeos que mudaram desde o rascunho)."""
    missing, changed = [], []
    for item in data["videos"]:
        path = Path(item["path"])
        try:
            info = path.stat()
        except OSError:
            missing.append(path.name)
            continue
        if info.st_size != item.get("size") or abs(info.st_mtime - item.get("mtime", 0)) > 2:
            changed.append(path.name)
    return missing, changed
