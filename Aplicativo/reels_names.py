"""Trocar o nome de um Reel pronto sem perder a ligação com o projeto de onde ele veio."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re

ENDING = re.compile(r"(?:_AJUSTADO(?: \d+)?|_EDITADO)+$")


def next_stem(folder: Path, kind: str) -> str:
    """Nome bonito para um arquivo novo: "Reels Studio - Foto 3". O número é o primeiro ainda sem uso na pasta."""
    base = f"Reels Studio - {kind} "
    try:
        used = {int(found.group(1)) for item in os.listdir(folder)
                if (found := re.match(re.escape(base) + r"(\d+)(?!\d)", item, re.I))}
    except OSError:
        used = set()
    return base + str(next(number for number in range(1, len(used) + 2) if number not in used))


def _book(folder: Path) -> Path:
    return folder / ".nomes.json"


def _read(folder: Path) -> dict[str, str]:
    try:
        data = json.loads(_book(folder).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(key): str(value) for key, value in data.items()} if isinstance(data, dict) else {}


def shown(video: Path) -> str:
    """O nome que a pessoa vê, sem os finais que o app coloca."""
    return Path(video).stem.replace("_EDITADO", "").replace("_AJUSTADO", " (ajustado)")


def project_of(video: Path) -> str:
    """Nome do projeto de onde o vídeo saiu, mesmo depois de trocar o nome dele."""
    name = ENDING.sub("", Path(video).stem)
    return _read(Path(video).parent).get(name.casefold(), name)


def rename(video: Path, name: str) -> Path:
    """Troca o nome do vídeo e das capas dele. Nunca grava por cima de outro arquivo."""
    video = Path(video)
    folder, project = video.parent, project_of(video)
    target = folder / f"{name}{video.suffix}"
    if target.name == video.name:
        return video
    if target.exists() and not target.samefile(video):
        raise FileExistsError("Já existe um vídeo com esse nome. Escolha outro.")
    covers = [path for path in folder.iterdir() if path.suffix.casefold() == ".jpg"
              and re.fullmatch(re.escape(video.stem) + r"_capa.*", path.stem)]
    os.rename(video, target)
    for cover in covers:
        try:
            os.rename(cover, folder / (name + cover.name[len(video.stem):]))
        except OSError:  # a capa continua lá com o nome antigo
            pass
    book = _read(folder)
    book[ENDING.sub("", name).casefold()] = project
    partial = folder / ".nomes.tmp"
    try:
        partial.write_text(json.dumps(book, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(partial, _book(folder))
    except OSError:  # o vídeo já está com o nome novo; só a ligação com os originais se perde
        partial.unlink(missing_ok=True)
    return target


def recycle(video: Path) -> None:
    """Manda o vídeo e as capas dele para a Lixeira do Windows (dá para recuperar)."""
    import ctypes
    from ctypes import wintypes

    class Operation(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_uint16), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]

    video = Path(video).resolve()

    def send(path: Path) -> None:
        # apagar, podendo desfazer; calado, mas avisa se o disco não tiver Lixeira
        flags = 0x40 | 0x10 | 0x4 | 0x400 | 0x4000
        names = ctypes.create_unicode_buffer(str(path) + "\0")
        operation = Operation(None, 3, ctypes.cast(names, wintypes.LPCWSTR), None, flags, False, None, None)
        if ctypes.windll.shell32.SHFileOperationW(ctypes.byref(operation)) or operation.fAnyOperationsAborted \
                or path.exists():
            raise PermissionError("Não consegui apagar. O vídeo pode estar aberto em algum lugar.")

    covers = [path for path in video.parent.iterdir() if path.suffix.casefold() == ".jpg"
              and re.fullmatch(re.escape(video.stem) + r"_capa.*", path.stem)]
    send(video)
    for cover in covers:
        try:
            send(cover)
        except OSError:
            pass
