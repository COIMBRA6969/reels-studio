"""O que está sendo montado fica guardado sozinho (fechou o app, volta igual) e dá para desfazer."""
from __future__ import annotations

import json
import os
from pathlib import Path

FILE = "reels_rascunho.json"
STEPS = 30


def _target(studio) -> Path:
    import reels_theme as theme

    return theme.preference_path(studio.root).with_name(FILE)


def snapshot(studio) -> dict | None:
    """None quando não há nada montado."""
    if not studio.parts:
        return None
    link = studio.edit_reference_link.get().strip()
    reference = studio.edit_reference
    return {"partes": [str(part) for part in studio.parts],
            "cortes": {str(part): list(studio.trims[part]) for part in studio.parts if part in studio.trims},
            "apoio": [str(part) for part in studio.parts if part in studio.visual_parts],
            "pasta": studio.staged.name if studio.staged is not None else None,
            "nome": studio.project_title.get(), "musica": str(studio.music) if studio.music else None,
            "referencia": str(reference) if reference else "", "referencia_arquivo": isinstance(reference, Path),
            "link": link, "tipo": studio.mode.get(), "texto": studio.opening_caption,
            "filtro": studio.color_filter.get(), "transicao": studio.transition.get()}


def keep(studio) -> None:
    """Grava só quando algo mudou. Sem espaço ou sem permissão, o app segue igual."""
    record = snapshot(studio)
    if record == studio.draft_saved:
        return
    try:
        target = _target(studio)
        if record is None:
            target.unlink(missing_ok=True)
        else:
            partial = target.with_suffix(".part")
            partial.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
            os.replace(partial, target)
        studio.draft_saved = record
    except (OSError, ValueError):
        pass


def restore(studio) -> bool:
    """Traz de volta o que estava montado. Arquivos que sumiram ficam de fora."""
    try:
        data = json.loads(_target(studio).read_text(encoding="utf-8"))
        wanted = [Path(item) for item in data["partes"]]
        folder = data.get("pasta")
    except (OSError, ValueError, KeyError, TypeError):
        return False
    staged = studio.root / "Brutos" / folder if isinstance(folder, str) and folder else None
    parts = [part for part in wanted if part.is_file()]
    if not parts or (staged is not None and not staged.is_dir()):
        return False  # o arquivo fica: o disco pode voltar (pendrive, HD externo)

    def text(name: str) -> str:
        value = data.get(name)
        return value if isinstance(value, str) else ""

    studio.parts, studio.staged = parts, staged
    cuts = data.get("cortes") if isinstance(data.get("cortes"), dict) else {}
    studio.trims = {}
    for part in parts:
        cut = cuts.get(str(part))
        if (isinstance(cut, list) and len(cut) == 2 and type(cut[0]) in (int, float)
                and (cut[1] is None or type(cut[1]) in (int, float))):
            studio.trims[part] = tuple(cut)
    support = data.get("apoio") if isinstance(data.get("apoio"), list) else []
    studio.visual_parts = {part for part in parts if str(part) in support}
    studio.project_title.set(text("nome"))
    studio.opening_caption = text("texto")[:170]
    studio.music = Path(text("musica")) if text("musica") and Path(text("musica")).is_file() else None
    reference = text("referencia")
    if data.get("referencia_arquivo"):
        studio.edit_reference = Path(reference) if Path(reference).is_file() else None
    else:
        studio.edit_reference = reference or None
    studio.edit_reference_link.set(studio.edit_reference if isinstance(studio.edit_reference, str) else text("link"))
    if text("tipo") in ("fala", "visual"):
        studio.mode.set(text("tipo"))
    studio.choose_look(text("filtro"), text("transicao"))
    studio.draft_saved = snapshot(studio)
    studio.refresh_list()
    lost = len(wanted) - len(parts)
    studio.show_status("Trouxe de volta o que você estava montando." +
                       (f" {lost} arquivo(s) não estão mais no lugar." if lost else ""))
    return True


def remember_step(studio) -> None:
    """Guarda a lista como estava, antes de tirar ou mudar a ordem."""
    studio.undo_steps.append((list(studio.parts), dict(studio.trims), set(studio.visual_parts), studio.selected() or 0))
    del studio.undo_steps[:-STEPS]


def undo(studio) -> None:
    if not studio.undo_steps or studio.busy or studio.staged is not None:
        return
    parts, trims, visual, selected = studio.undo_steps.pop()
    studio.parts, studio.trims, studio.visual_parts = parts, trims, visual
    studio.refresh_list(selected)
    studio.show_status("Desfeito.")


def forget_steps(studio) -> None:
    """A lista mudou de outro jeito (arquivos novos, outra pasta): o desfazer antigo não vale mais."""
    studio.undo_steps.clear()
