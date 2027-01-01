"""Mandar um vídeo em edição para outra pessoa: um arquivo .reels com os vídeos, as músicas e os cortes. Sem tela."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import zipfile

import reels_cut_draft as draft
import reels_names
import reels_photo_edit as engine
from reels_photo_send import SendError, bring_filter

MARK, INSIDE = "reels-studio-video.json", "arquivos/"
KINDS = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi", ".mp3", ".m4a", ".aac", ".wav", ".ogg", ".opus", ".flac", ".wma",
         ".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"}
PROGRAM = "programa:"  # som que já vem no Reels Studio


def _places(data: dict):
    """(dicionário, chave) de cada caminho de arquivo da edição."""
    look = data["look"]
    yield from ((item, "path") for name in ("effects", "speeches", "insets") for item in look.get(name) or [])
    yield from ((item, "content") for item in look.get("stickers") or [] if item.get("kind") == "imagem")
    for part, key in ((look.get("music"), "path"), (look.get("chroma"), "picture")):
        if part and part.get(key):
            yield part, key


def send(root: Path, target: Path, folder: Path, note: str, progress=lambda done, total: None) -> Path:
    """``target``: o rascunho. Devolve o .reels, com nome livre em ``folder``."""
    data = draft.load(target)
    if data is None:
        raise SendError("Não consegui ler o trabalho guardado.")
    names: dict[str, str] = {}

    def along(path: Path) -> str:
        key = os.path.normcase(str(path))
        if key not in names:
            names[key] = f"{len(names) + 1:02d} {re.sub(r'[^A-Za-z0-9 _-]', '_', path.stem)[:50].strip()}{path.suffix.lower()}"
            files.append((path, names[key]))
        return names[key]

    files: list[tuple[Path, str]] = []
    for item in data["videos"]:
        item["path"] = along(Path(item["path"]))
    for part, key in _places(data):
        path, copy = Path(part[key]), part.pop("copy", None)
        if path.parent.name == "sons" and path.parent.parent.name == "Modelos":
            part[key] = PROGRAM + path.name
            continue
        kept = target.parent / copy if copy else path
        part[key] = along(kept if kept.is_file() else path)
    gone = next((path.name for path, _name in files if not path.is_file()), None)
    if gone:
        raise SendError(f"Não achei {gone}. Ele saiu do lugar onde estava.")
    total, done = max(1, sum(path.stat().st_size for path, _name in files)), 0
    folder.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(folder).free < total + (200 << 20):
        raise SendError("Não há espaço no disco para criar o arquivo.")
    final = folder / f"{reels_names.next_stem(folder, 'Vídeo editável')}.reels"
    partial = final.with_name(final.name + ".parcial")
    try:
        with zipfile.ZipFile(partial, "w", zipfile.ZIP_STORED) as out:
            out.writestr(MARK, json.dumps({"formato": 1, "recado": note[:500]}, ensure_ascii=False))
            out.writestr("projeto.json", json.dumps(data, ensure_ascii=False))
            extras = [(draft.voice_of(target), "voz.wav"), (draft.thumbnail_of(target), "mini.jpg"),
                      (engine.MINE / f"{data['look'].get('filter', '')}.cube", f"filtros/{data['look'].get('filter', '')}.cube")]
            for path, name in [*((path, INSIDE + name) for path, name in files), *extras]:
                if not path.is_file():
                    continue
                with path.open("rb") as source, out.open(zipfile.ZipInfo.from_file(path, name), "w", force_zip64=True) as copy:
                    while block := source.read(4 << 20):
                        copy.write(block)
                        done += len(block)
                        progress(min(done, total), total)
        os.replace(partial, final)
    finally:
        partial.unlink(missing_ok=True)
    return final


def receive(root: Path, path: Path, progress=lambda done, total: None) -> tuple[Path, str]:
    """Guarda os arquivos em Projetos/Recebidos e a edição entre os rascunhos. Devolve (rascunho, recado)."""
    wrong = SendError("Este arquivo está incompleto ou estragado. Peça para mandarem de novo.")
    folder = root / "Projetos" / "Recebidos"
    folder.mkdir(parents=True, exist_ok=True)
    number = next(number for number in range(1, 100_000) if not (folder / str(number)).exists())
    folder = folder / str(number)
    folder.mkdir()
    try:
        with zipfile.ZipFile(path) as pack:
            mark, data = json.loads(pack.read(MARK)), json.loads(pack.read("projeto.json"))
            files = {item.filename[len(INSIDE):]: item for item in pack.infolist() if item.filename.startswith(INSIDE)}
            files = {name: item for name, item in files.items() if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _-]*\.[a-z0-9]+", name)
                     and Path(name).suffix in KINDS}
            total = max(1, sum(item.file_size for item in files.values()))
            if len(files) > 200 or shutil.disk_usage(folder).free < total + (200 << 20):
                raise SendError("Não há espaço no disco para abrir este vídeo.")
            if data["versao"] != draft.VERSION or not data["videos"] or not all(item["path"] in files for item in data["videos"]):
                raise wrong
            done = 0
            for name, item in files.items():
                with pack.open(item) as source, open(folder / name, "xb") as out:
                    while block := source.read(4 << 20):
                        out.write(block)
                        done += len(block)
                        progress(min(done, total), total)
            look, sounds = data["look"], root / "Modelos" / "sons"
            for part, key in list(_places(data)):  # só vale o que veio no arquivo ou o som do programa
                value = str(part[key])
                part.pop("copy", None)
                known = sounds / Path(value[len(PROGRAM):]).name if value.startswith(PROGRAM) else folder / value if value in files else None
                part[key] = str(known or folder / "faltou")
            if look.get("chroma") and look["chroma"].get("picture") and not Path(look["chroma"]["picture"]).is_file():
                look["chroma"]["picture"] = ""
            called = look.get("filter") or "Original"
            if called not in engine.BUILT_IN and f"filtros/{called}.cube" in pack.namelist() and not re.search(r'[<>:"/\\|?*]', called):
                look["filter"] = bring_filter(called, pack.read(f"filtros/{called}.cube"))
            videos = [folder / item["path"] for item in data["videos"]]
            data.update(videos=[draft.stamp(video) for video in videos], pronto=False)
            target = draft.path_for(root, videos[0])
            target.parent.mkdir(parents=True, exist_ok=True)
            for name, place in (("voz.wav", draft.voice_of(target)), ("mini.jpg", draft.thumbnail_of(target))):
                if name in pack.namelist():
                    with pack.open(name) as source, open(place, "wb") as out:
                        shutil.copyfileobj(source, out)
            target.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            return target, str(mark.get("recado") or "")[:500]
    except SendError:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError, zipfile.BadZipFile, NotImplementedError, RuntimeError) as error:
        shutil.rmtree(folder, ignore_errors=True)
        raise wrong from error
