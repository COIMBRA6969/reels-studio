"""Onde os vídeos e as fotos são salvos: a pasta do app ou a que a pessoa escolheu. Vale para o Reels Studio e para o Foco. Sem tela.

Com a mesma pasta para os dois, cada um vai para uma pasta dentro dela: ``Vídeos`` e ``Fotos``. Pasta que sumiu (pen drive
fora, por exemplo) nunca faz perder o trabalho: salva na pasta de sempre.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import reels_prefs

INSIDE = {"videos": "Vídeos", "fotos": "Fotos"}
OLD = "pastas_antigas"  # onde já houve vídeos prontos: continuam em Meus Reels
VIDEOS = {".mp4", ".mov", ".mkv", ".webm"}


def same(one: str, two: str) -> bool:
    return bool(one and two) and os.path.normcase(os.path.normpath(one)) == os.path.normcase(os.path.normpath(two))


def pick(kind: str, chosen: dict, default: Path) -> Path:
    """``chosen`` = {"videos": pasta ou "", "fotos": pasta ou ""}."""
    base = chosen.get(kind) or ""
    if not base:
        return default
    folder = Path(base) / INSIDE[kind] if same(chosen.get("videos") or "", chosen.get("fotos") or "") else Path(base)
    try:
        if Path(base).is_dir():
            folder.mkdir(exist_ok=True)
            return folder
    except OSError:
        pass
    return default


def chosen(root) -> dict:
    return {kind: reels_prefs.get(root, f"pasta_{kind}") for kind in INSIDE}


def videos(root, usual: str = "Prontos") -> Path:
    return pick("videos", chosen(root), Path(root) / usual)


def photos(root, *usual: str) -> Path:
    return pick("fotos", chosen(root), Path(root, *(usual or ("Fotos", "Editadas"))))


def choose(root, kind: str, folder: str) -> bool:
    """Troca a pasta ("" = a do app) e lembra a antiga."""
    before = reels_prefs.get(root, f"pasta_{kind}")
    if not reels_prefs.put(root, f"pasta_{kind}", folder):
        return False
    if kind == "videos" and before and not same(before, folder):
        kept = [name for name in reels_prefs.get(root, OLD).split("|") if name and not same(name, before)]
        reels_prefs.put(root, OLD, "|".join([before, *kept][:8]))
    return True


def _extra(root) -> list[Path]:
    """Pastas fora do app que têm ou tiveram vídeos."""
    found = []
    for base in (chosen(root)["videos"], *reels_prefs.get(root, OLD).split("|")):
        for folder in (Path(base), Path(base) / INSIDE["videos"]) if base else ():
            if folder not in found and folder != Path(root) / "Prontos":
                found.append(folder)
    return found


def _files(folder: Path) -> list[Path]:
    try:
        return [path for path in folder.iterdir() if path.suffix.casefold() in VIDEOS and path.is_file()]
    except OSError:
        return []


def ready(root) -> list[Path]:
    """Os Reels prontos. Fora da pasta do app, só os que o app fez: os outros vídeos da pessoa não entram na lista."""
    return _files(Path(root) / "Prontos") + [path for folder in _extra(root) for path in _files(folder)
                                             if "_EDITADO" in path.stem or "_AJUSTADO" in path.stem]


def all_videos(root) -> list[tuple[str, Path]]:
    """(nome da pasta, vídeo) para escolher na agenda."""
    return [(folder.name or str(folder), path) for folder in (Path(root) / "Prontos", Path(root) / "Cortados", *_extra(root)) for path in _files(folder)]


def said(root, path) -> str:
    """A pasta do arquivo do jeito que a pessoa entende."""
    parent = Path(path).parent
    try:
        return ", pasta ".join(parent.resolve().relative_to(Path(root).resolve()).parts)
    except ValueError:
        return str(parent)


def spread(folders) -> list[Path]:
    """As pastas e, dentro delas, as que o Foco fez para cada jogo."""
    found = []
    for folder in dict.fromkeys(Path(folder) for folder in folders):
        found.append(folder)
        try:
            inside = [Path(entry.path) for entry in os.scandir(folder) if entry.is_dir()][:300]
        except OSError:
            continue
        for child in inside:
            try:
                if child not in found and any(entry.name.startswith("Foco-") for entry in os.scandir(child)):
                    found.append(child)
            except OSError:
                continue
    return found


def recorded(root) -> list[Path]:
    """Pastas que a pessoa escolheu no Foco para as gravações."""
    try:
        base = json.loads((Path(root) / "Aplicativo" / "foco_ajustes.json").read_text(encoding="utf-8")).get("pasta_videos")
    except (OSError, ValueError, AttributeError):
        return []
    return [Path(base), Path(base) / INSIDE["videos"]] if isinstance(base, str) and base else []
