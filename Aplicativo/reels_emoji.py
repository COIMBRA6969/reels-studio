"""Figurinhas atuais (Noto 3D, do Google, licença livre OFL) guardadas em ``Modelos/figurinhas/figurinhas.zip``.

Quem desenha emoji pede ``image`` primeiro; só o que faltar usa a fonte do Windows, que é antiga.
"""
from __future__ import annotations

from functools import lru_cache
from io import BytesIO
from pathlib import Path
from threading import Lock
import zipfile

from PIL import Image

PACK = Path(__file__).resolve().parent.parent / "Modelos" / "figurinhas" / "figurinhas.zip"
_lock = Lock()


def key(emoji: str) -> str:
    return "-".join(f"{ord(char):x}" for char in emoji if char not in "\ufe0e\ufe0f")


@lru_cache(maxsize=1)
def _pack():
    """(zip aberto, nomes, apelidos). Sem o arquivo, o app segue com a fonte do Windows."""
    try:
        opened = zipfile.ZipFile(PACK)
        same = dict(line.split() for line in opened.read("iguais.txt").decode("ascii").splitlines())
    except (OSError, KeyError, ValueError, zipfile.BadZipFile):
        return None, frozenset(), {}
    return opened, frozenset(name[:-5] for name in opened.namelist() if name.endswith(".webp")), same


def has(emoji: str) -> bool:
    _opened, names, same = _pack()
    name = key(emoji)
    return bool(name) and same.get(name, name) in names


@lru_cache(maxsize=64)
def image(emoji: str) -> Image.Image | None:
    """O desenho em fundo transparente, sem margem, com até 192 pontos. Não altere: é o guardado."""
    opened, names, same = _pack()
    name = key(emoji)
    name = same.get(name, name)
    if not name or name not in names:
        return None
    with _lock:
        data = opened.read(name + ".webp")
    made = Image.open(BytesIO(data)).convert("RGBA")
    box = made.getbbox()
    return made.crop(box) if box else None


def fit(emoji: str, side: int) -> Image.Image | None:
    """O desenho com o lado maior em ``side``."""
    found = image(emoji)
    if found is None:
        return None
    scale = side / max(found.size)
    return found.resize((max(1, round(found.width * scale)), max(1, round(found.height * scale))), Image.Resampling.LANCZOS)


TONES = ("", "\U0001f3fb", "\U0001f3fc", "\U0001f3fd", "\U0001f3fe", "\U0001f3ff")


@lru_cache(maxsize=1)
def names() -> tuple[tuple[str, str, str, str], ...]:
    """(assunto, emoji, nome, palavras para busca), na ordem dos teclados de celular."""
    try:
        lines = (PACK.parent / "nomes.txt").read_text(encoding="utf-8").splitlines()
    except OSError:
        return ()
    made = []
    for line in lines:
        group, emoji, name, words = line.split("\t")
        made.append((group, emoji, name, plain(f"{name} {words}")))
    return tuple(made)


def plain(text: str) -> str:
    """Sem acento e em minúsculas, para a busca achar "coracao"."""
    from unicodedata import combining, normalize
    return "".join(char for char in normalize("NFKD", text.casefold()) if not combining(char))


def search(text: str) -> list[tuple[str, str]]:
    """(emoji, nome). Todas as palavras precisam aparecer; começo de palavra vem antes."""
    wanted = plain(text).split()
    found = []
    for place, (_group, emoji, name, words) in enumerate(names()):
        if emoji == text.strip():
            return [(emoji, name)]
        if wanted and all(word in words for word in wanted):
            tokens, title = words.split(), plain(name).split()
            found.append((-sum((word in title) * 4 + any(token.startswith(word) for token in tokens) * 2 + (word in tokens) for word in wanted),
                          place, emoji, name))
    return [(emoji, name) for _score, _place, emoji, name in sorted(found)]


def toned(emoji: str, tone: str) -> str:
    """O mesmo emoji com o tom de pele, se existir."""
    if not tone:
        return emoji
    for made in (emoji[0] + tone + emoji[1:].lstrip("\ufe0f"),
                 "\u200d".join(part[0] + tone + part[1:].lstrip("\ufe0f") for part in emoji.split("\u200d"))):
        if has(made):
            return made
    return emoji
