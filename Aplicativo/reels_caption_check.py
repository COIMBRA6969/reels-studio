"""Confere o texto escrito na abertura do Reel pronto. Só lê; nunca altera arquivos."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
from pathlib import Path
import re
import tempfile

RIGHT, DIFFERENT, WRONG = "certo", "diferente", "errado"
FIX = "Para corrigir, abra Legendas, escreva o texto em Foto + reação e crie de novo."


def opening_text(root: Path, video: Path, first: float | None = None) -> str:
    """Text burned into the first scene, or "" when there is none that can be read."""
    from reels_caption_read import read_opening_caption
    from reels_reference import reference_timeline

    root = Path(root)
    if first is None:
        scenes = reference_timeline(Path(video), root / "Ferramentas" / "ffmpeg")[0]["scenes"]
        first = scenes[0]["end"] - scenes[0]["start"] if scenes else 0
    if first < .65:
        return ""
    with tempfile.TemporaryDirectory(prefix="conferir_legenda_", dir=root / "Temp") as work:
        return read_opening_caption(root, Path(video), min(first, 8.0), Path(work), guess=False)


def judge(mine: str, reference: str | None = None) -> tuple[str, str] | None:
    """(level, explanation) for the caption, or None when there is nothing to check."""
    from reels_caption_read import doubtful_words

    shown = " ".join(mine.split())
    wrong = doubtful_words(mine)
    if wrong:
        return WRONG, f"Parece haver letra errada em “{wrong[0]}”. {FIX}"
    if reference:
        if not mine:
            return WRONG, f"A referência tem texto na abertura e no seu não consegui ler. {FIX}"
        plain = lambda text: re.sub(r"[\W_]+", " ", text.casefold()).strip()
        if SequenceMatcher(None, plain(mine), plain(reference), False).ratio() >= .97:
            return RIGHT, "Mesmo texto da referência."
        return DIFFERENT, f"O texto está diferente da referência. Se não foi de propósito: {FIX[0].lower()}{FIX[1:]}"
    return (RIGHT, f"Li na abertura: {shown}") if mine else None


def both(root: Path, reference: Path, mine: Path, first=(None, None)) -> tuple[str, str]:
    with ThreadPoolExecutor(2) as pool:
        texts = [pool.submit(opening_text, root, path, start) for path, start in zip((reference, mine), first)]
        return texts[0].result(), texts[1].result()
