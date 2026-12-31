"""Censurar palavrão: acha o que a pessoa quer esconder no próprio vídeo e tapa o som. Só motor, sem janela.

Uso:
    hits = find(palavras)                        # palavras: [(início, fim, texto), …] ou frases da legenda
    ranges = widen([h for h in hits if h.sure], palavras, duracao)
    loud = measure(video, ranges)
    trecho = audio_filter(ranges, "bip", 48000, duracao, loud)
    chains.append(f"[heard]{trecho}[censurado]") # mesmo jeito do fx.voice_filter
    texto = mask("Que porra é essa?", hits)      # "Que p***a é essa?"

Os tempos de ``ranges`` são os do som que entra no filtro (ou do WAV). Se o vídeo foi cortado ou acelerado,
converta os tempos antes. No render, ponha o trecho depois da limpeza de ruído e do efeito de voz e antes da
mistura com música e narração (senão o bip leva eco ou é tratado como ruído).
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import math
from pathlib import Path
import re
import subprocess
import unicodedata
import wave

import numpy as np

MODES = ("bip", "silencio", "abafado")
BEFORE, AFTER = .06, .09  # folga posta antes e depois de cada trecho
INTO = .03  # quanto a folga pode entrar na palavra vizinha
LATE = .16  # depois de uma pausa o reconhecedor marca o começo atrasado: a folga vai até aqui, só na pausa
JOIN = .12  # trechos separados por menos que isto viram um só
FADE = .008  # entrada e saída suaves, por dentro do trecho (sem estalo)
SHORTEST = .05
TONE = 1000.0
BIP_BELOW = 6.0  # o bip fica tantos dB abaixo da fala
LOWPASS = 220.0  # "abafado": corta tudo que faz entender a palavra
LOWPASS_Q = .707
MUFFLED = .5  # volume do que sobra no "abafado"


# ---------------------------------------------------------------- listas
def _forms(text: str) -> tuple[str, ...]:
    return tuple(item.strip() for item in text.split(",") if item.strip())


# Palavrões certos: já vêm marcados.
_SURE = _forms("""
porra, porras, porrinha, porrinhas, porrona,
caralho, caralhos, caralha, caralhada, caralhinho, caralhinhos, caralinho, caraio, carai, caraleo, krl, crl, crlh, karalho,
cacete, cacetada, cacetinho, kct,
merda, merdas, merdinha, merdinhas, merdão, merdona, merdeiro, merdeira, merdaria,
bosta, bostas, bostinha, bostinhas, bostão, bostona,
puta, putas, puto, putos, putinha, putinhas, putinho, putinhos, putona, putonas, putão, putaria, putarias, putada, putero, puteiro, putaço,
foda, fodas, fodase, fodinha, fodão, fodões, fodona, fodonas, fodástico, fodástica,
foder, fode, fodo, fodem, fodemos, fodi, fodeu, foderam, fodendo, fodia, fodiam, foderá, foderia, fodesse, fodam,
fodido, fodida, fodidos, fodidas,
fuder, fude, fudeu, fuderam, fudendo, fudia, fudi, fudido, fudida, fudidos, fudidas,
cu, cus, cuzão, cuzões, cuzona, cuzonas, cuzinho, cuzinhos,
cagar, caga, cago, cagam, cagou, caguei, cagaram, cagando, cague, cagado, cagada, cagados, cagadas, cagão, cagões, cagona, cagonas,
cagaço,
buceta, bucetas, bucetinha, bucetão, boceta, bocetas, bocetinha, xoxota, xoxotas, xereca, xerecas, xavasca, xota,
piroca, pirocas, piroquinha, pirocão, pirocudo, caralhudo,
punheta, punhetas, punheteiro, punheteira, punheteiros, siririca, boquete, boquetes, boqueteiro, boqueteira,
escroto, escrota, escrotos, escrotas, escrotice,
corno, cornos, corna, cornas, cornudo, cornuda, corninho, chifrudo, chifruda,
viado, viados, viadinho, viadinhos, viadão, viadagem, boiola, boiolas,
fdp, fdps, pqp, vtnc, vtmnc, vsf, vsfd, tnc, pnc, vsfder
""")

# Expressões: valem inteiras. Entre parênteses ficam as palavras que a legenda esconde.
_PHRASES = _forms("""
filho da (puta), filha da (puta), filhos da (puta), filhas da (puta), filhos das (putas), filhas das (putas),
filho de (puta), filho de uma (puta), filha de uma (puta), filho duma (puta), filha duma (puta),
(puta) que pariu, (puta) que o pariu, (puta) que te pariu, (puta) merda,
vai tomar no (cu), vai toma no (cu), vai tomar no (rabo), tomar no (cu), toma no (cu), tomou no (cu), pau no (cu),
vai se (foder), vai se (fuder), vá se (foder), vá se (fuder), vai te (foder), vai te (fuder), que se (foda), que se (fodam),
vai pra (puta) que pariu, casa do (caralho), seu (arrombado), sua (arrombada), seu (bosta), seu (merda),
filho da (mãe)
""")

# Podem ser palavra comum: aparecem na lista, mas desmarcadas.
_UNSURE = _forms("""
pinto, pintos, pintinho, pau, paus, pauzinho, saco, sacos, galinha, galinhas, veado, veados, bicha, bichas, bichinha,
rola, rolas, pica, picas, vara, grelo, bunda, bundas, bundão, bundona, rabo, rabão, gozar, gozou, gozada, porrada, porradas,
arrombado, arrombada, arrombados, arrombadas, pentelho, pentelhos, piranha, piranhas, vaca, cadela, vagabundo, vagabunda,
safado, safada, desgraça, desgraçado, desgraçada, babaca, babacas, otário, otária, otários, idiota, idiotas, imbecil,
imbecis, trouxa, retardado, retardada, filho da mãe
""")

DEFAULT_WORDS: tuple[str, ...] = tuple(dict.fromkeys(
    (*_SURE, *(item.replace("(", "").replace(")", "") for item in _PHRASES), *_UNSURE)))

# Escritas com acento que são outra palavra (cágado é o bicho; porá é do verbo pôr).
_INNOCENT = frozenset(_forms("cágado, cágados, porá, cocô"))
_INNOCENT_PHRASES = _forms("pica pau, pica paus, pau brasil, pau a pique, pau de selfie, pinto no lixo")
_PRONOUNS = frozenset("se te me lo la los las".split())
_LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "8": "b", "@": "a", "$": "s",
                       "!": "i"})


# ---------------------------------------------------------------- texto
def _fold(word: str) -> str:
    """Minúsculas, sem acento, números trocados por letra e só letras (mantém as repetições)."""
    text = unicodedata.normalize("NFD", str(word).casefold())
    text = "".join(char for char in text if not unicodedata.combining(char))
    text = re.sub(r"^[^a-z0-9@$]+|[^a-z0-9@$]+$", "", text)  # "porra!" não vira "porrai"
    if not re.search("[a-z]", text):
        return ""
    return re.sub("[^a-z]", "", text.translate(_LEET))


def normalize(word: str) -> str:
    """Forma de comparação: "P0RRA!", "pooorra" e "Pôrra" viram "pora"."""
    return re.sub(r"(.)\1+", r"\1", _fold(word))


def _runs(folded: str) -> tuple:
    return tuple((match[1], len(match[0])) for match in re.finditer(r"(.)\1*", folded))


def _enough(said: tuple, listed: tuple) -> bool:
    """Repetir letra a mais vale ("pooorra"); faltar letra dobrada não ("pora" não é "porra")."""
    return len(said) == len(listed) and all(a == b and n >= m for (a, n), (b, m) in zip(said, listed))


@dataclass(frozen=True)
class Hit:
    start: float
    end: float
    text: str  # como foi ouvido (a expressão inteira, quando for o caso)
    masked: str  # como vai para a legenda
    phrase: int  # número da frase da legenda (0 quando ``words`` é uma lista solta)
    index: int  # posição da primeira palavra dentro da frase (ou na lista solta)
    sure: bool = True  # False: mostrar desmarcado
    count: int = 1  # quantas palavras da lista o trecho pega


@dataclass(frozen=True)
class _Token:
    start: float
    end: float
    raw: str
    phrase: int
    index: int
    hyphen: tuple = ()  # pedaços de uma palavra com hífen


def _flat(words) -> list[_Token]:
    """Aceita [(início, fim, texto)] ou frases da legenda (com .words; se vazio, o .text é repartido no tempo)."""
    found = []
    for number, item in enumerate(words):
        if hasattr(item, "text"):
            inside = list(item.words)
            if not inside:  # a pessoa corrigiu o texto: tempo proporcional ao tamanho de cada palavra
                parts = item.text.split()
                total, at = sum(len(part) + 1 for part in parts) or 1, float(item.start)
                for part in parts:
                    length = (item.end - item.start) * (len(part) + 1) / total
                    inside.append((at, at + length, part))
                    at += length
            found += [_Token(float(a), float(b), str(c).strip(), number, i) for i, (a, b, c) in enumerate(inside)]
        else:
            start, end, raw = item
            found.append(_Token(float(start), float(end), str(raw).strip(), 0, number))
    return found


def _bleeped(raw: str) -> bool:
    """O reconhecedor já escondeu: "p***", "f**a-se", "[ __ ]", "#@$%"."""
    return bool(re.search(r"\*{2,}|[^\W\d_]\*[^\W\d_]|__|[#%&]{2,}|[#@$%&]{4,}|♯{2,}|•{2,}", raw))


@lru_cache(maxsize=4096)
def _key(text: str) -> tuple:
    return tuple(_runs(folded) for folded in (_fold(part) for part in re.split(r"[\s\-]+", text)) if folded)


def _index(entries) -> dict:
    """{formas sem repetição: [(corridas, sure, quais esconder)]}"""
    table: dict = {}
    for text, sure in entries:
        hidden, parts = [], []
        for part in text.split():
            hidden.append("(" in part or ")" in part)
            parts.append(part.strip("()"))
        runs = _key(" ".join(parts))
        if not runs:
            continue
        if not any(hidden):
            hidden = [True] * len(runs)
        key = tuple("".join(letter for letter, _ in word) for word in runs)
        table.setdefault(key, []).append((runs, sure, tuple(hidden)))
    return table


def _lookup(table: dict, said: list) -> tuple | None:
    """A melhor entrada para essa sequência de palavras (certa ganha de duvidosa)."""
    key = tuple("".join(letter for letter, _ in word) for word in said)
    best = None
    for runs, sure, hidden in table.get(key, ()):
        if all(_enough(a, b) for a, b in zip(said, runs)) and (best is None or sure and not best[0]):
            best = (sure, hidden)
    return best


_DEFAULT = None


def _default_table() -> dict:
    global _DEFAULT
    if _DEFAULT is None:
        _DEFAULT = _index([*((w, False) for w in _UNSURE), *((w, True) for w in _SURE), *((w, True) for w in _PHRASES)])
    return _DEFAULT


def _mask_word(word: str) -> str:
    """Esconde o meio, guardando pontuação, aspas, maiúscula e emoji."""
    if _bleeped(word):
        return word
    places = [i for i, char in enumerate(word) if char.isalnum() or char in "@$"]
    if not places:
        return word
    letters = list(word)
    for place in (places[1:-1] if len(places) > 2 else places[1:]):
        letters[place] = "*"
    return "".join(letters)


def _mask_token(raw: str, hide: bool) -> str:
    if not hide:
        return raw
    if "-" in raw:  # "Foda-se" -> "F**a-se"
        return "-".join(part if _fold(part) in _PRONOUNS else _mask_word(part) for part in raw.split("-"))
    return _mask_word(raw)


def _spoken(tokens: list[_Token]) -> list[tuple[int, str, str]]:
    """(token, pedaço, forma) de cada palavra; palavra com hífen abre em pedaços."""
    found = []
    for number, token in enumerate(tokens):
        parts = [part for part in re.split(r"[\s\-]+", token.raw) if _fold(part) or _bleeped(part)]
        found += [(number, part, _fold(part)) for part in parts]
    return found


def find(words, extra=(), removed=()) -> list[Hit]:
    """Trechos a esconder, em ordem. ``extra``: palavras ou expressões da pessoa; ``removed``: nunca marcar."""
    tokens = _flat(words)
    table = dict(_default_table())
    for key, entries in _index((w.replace("(", " ").replace(")", " "), True) for w in extra).items():
        table[key] = table.get(key, []) + entries
    skip = {_key(w) for w in removed} - {()}
    innocent = [tuple("".join(a for a, _ in word) for word in _key(text)) for text in _INNOCENT_PHRASES]
    longest = max(len(key) for key in table)
    parts = _spoken(tokens)
    found, at, taken = [], 0, set()

    def keys(first, size):
        return tuple("".join(a for a, _ in _runs(parts[first + i][2])) for i in range(size))

    def close(first, size):  # as palavras da expressão foram ditas em seguida
        return all(tokens[parts[i][0]].start - tokens[parts[i - 1][0]].end < 1.0 for i in range(first + 1, first + size))

    def add(first, size, sure, hidden):
        numbers = list(dict.fromkeys(parts[first + i][0] for i in range(size)))
        hide = {parts[first + i][0] for i in range(size) if hidden[i]}
        chosen = [tokens[n] for n in numbers]
        found.append(Hit(chosen[0].start, max(t.end for t in chosen), " ".join(t.raw for t in chosen),
                         " ".join(_mask_token(t.raw, n in hide) for n, t in zip(numbers, chosen)),
                         chosen[0].phrase, chosen[0].index, sure, len(chosen)))
        taken.update(numbers)

    while at < len(parts):
        number, piece, folded = parts[at]
        if number in taken:
            at += 1
            continue
        if any(keys(at, len(item)) == item for item in innocent if at + len(item) <= len(parts)):
            at += 2
            continue
        matched = 0
        for size in range(min(longest, len(parts) - at), 0, -1):
            chunk = parts[at:at + size]
            if any(n in taken for n, _, _ in chunk) or not close(at, size):
                continue
            said = [_runs(f) for _, _, f in chunk]
            if tuple(said) in skip:
                matched = size
                break
            entry = _lookup(table, said) if all(said) else None
            if not entry and size > 1 and any(_bleeped(p) for _, p, _ in chunk):  # "filho da p***"
                entry = _wildcard(table, [p for _, p, _ in chunk], said)
            if not entry:
                continue
            if size == 1:
                if len(_spoken([tokens[number]])) > 1:
                    break  # pedaço de palavra com hífen: decidido abaixo
                if piece.casefold().strip(".,!?;:\"'…") in _INNOCENT:
                    break
            add(at, size, *entry)
            matched = size
            break
        if matched:
            at += matched
            continue
        token = tokens[number]
        inside = [p for p in re.split(r"[\s\-]+", token.raw) if _fold(p)]
        if _bleeped(token.raw):
            add(at, 1, True, (True,))
        elif len(inside) > 1:  # "foda-se", "fuder-se"; "pica-pau" passa
            joined = _runs(_fold(token.raw))
            entry = None if (joined,) in skip else _lookup(table, [joined])
            rest = [p for p in inside if _fold(p) not in _PRONOUNS]
            if not entry and len(rest) == 1 and (_runs(_fold(rest[0])),) not in skip:
                entry = _lookup(table, [_runs(_fold(rest[0]))])
            if entry:
                add(at, 1, entry[0], (True,))
        at += 1
    return sorted(found, key=lambda hit: hit.start)


def _wildcard(table: dict, pieces: list, said: list) -> tuple | None:
    """Expressão em que o reconhecedor escondeu uma palavra: as outras têm de bater."""
    for key, entries in table.items():
        if len(key) != len(pieces):
            continue
        for runs, sure, hidden in entries:
            ok = True
            for piece, mine, listed, hide in zip(pieces, said, runs, hidden):
                if _bleeped(piece):
                    first = _fold(piece)[:1]
                    ok = hide and (not first or first == listed[0][0])
                else:
                    ok = _enough(mine, listed)
                if not ok:
                    break
            if ok:
                return sure, hidden
    return None


def mask(text: str, words) -> str:
    """``text`` com as palavras escondidas: "p***a". ``words``: textos ou Hits (só os que a pessoa marcou)."""
    targets = []
    for item in words:
        if isinstance(item, Hit):
            raws, masks = item.text.split(), item.masked.split()
        else:
            raws = str(item).split()
            table = _index([*((w, True) for w in _PHRASES)])
            said = [_runs(_fold(p)) for p in raws]
            entry = _lookup(table, said) if len(raws) > 1 and all(said) else None
            masks = [_mask_token(p, entry is None or entry[1][i]) for i, p in enumerate(raws)]
        key = [_fold(p) or p for p in raws]
        if len(raws) == len(masks) and key:
            targets.append((key, [a != b for a, b in zip(raws, masks)]))
    pieces = re.split(r"(\s+)", text)
    spots = [i for i in range(0, len(pieces), 2) if pieces[i]]
    said = [_fold(pieces[i]) or pieces[i] for i in spots]
    hide = set()
    for key, hidden in sorted(targets, key=lambda item: -len(item[0])):
        for first in range(len(said) - len(key) + 1):
            if said[first:first + len(key)] == key:
                hide.update(spots[first + i] for i, flag in enumerate(hidden) if flag)
    return "".join(_mask_token(piece, i in hide) for i, piece in enumerate(pieces))


# ---------------------------------------------------------------- tempos
def widen(hits, words, seconds: float) -> list[tuple[float, float]]:
    """Trechos de som a tapar: com folga, sem comer a palavra vizinha, juntando os próximos."""
    tokens = _flat(words)
    inside = [False] * len(tokens)
    for hit in hits:
        for i, token in enumerate(tokens):
            if token.start >= hit.start - .001 and token.end <= hit.end + .001:
                inside[i] = True
    others = [t for i, t in enumerate(tokens) if not inside[i]]
    found = []
    for hit in hits:
        before = max((t.end for t in others if t.start < hit.start), default=-1.0)
        after = min((t.start for t in others if t.start > hit.start), default=seconds + 1.0)
        start = max(hit.start - BEFORE, min(hit.start, before) - INTO)
        if before >= 0:
            start = min(start, max(before, hit.start - LATE))
        end = min(hit.end + AFTER, max(hit.end, after) + INTO)
        start, end = max(0.0, start), min(float(seconds), max(end, start + SHORTEST))
        if end > start:
            found.append((start, end))
    return [(round(a, 4), round(b, 4)) for a, b in _merged(found, JOIN)]


def _merged(ranges, gap: float) -> list[list[float]]:
    out: list[list[float]] = []
    for start, end in sorted(ranges):
        if out and start - out[-1][1] <= gap:
            out[-1][1] = max(out[-1][1], end)
        else:
            out.append([start, end])
    return out


def _clean(ranges, rate: int, seconds: float | None) -> list[tuple[float, float]]:
    """Ordenados, sem sobra, em amostras inteiras. Na ponta do vídeo não há rampa (senão vazaria som)."""
    kept = []
    for start, end in ranges:
        start, end = float(start), float(end)
        if seconds is not None:
            start, end = max(0.0, start), min(float(seconds), end)
        if end <= start:
            continue
        if end - start < SHORTEST:
            end = start + SHORTEST
        kept.append((start, end))
    out = []
    for start, end in _merged(kept, 0.0):
        start = -FADE if start <= 0 else round(start * rate) / rate
        end = seconds + FADE if seconds is not None and end >= seconds else round(end * rate) / rate
        out.append((start, end))
    return out


# ---------------------------------------------------------------- som
def _number(value: float) -> str:
    return f"{value:.6f}".rstrip("0").rstrip(".") or "0"


def _bip_peak(loudness: float | None) -> float:
    """Amplitude do bip: alguns dB abaixo da fala medida e nunca acima de -14 dBFS."""
    level = -24.0 if loudness is None else max(-60.0, min(-14.0, loudness - BIP_BELOW))
    return 10 ** (level / 20) * math.sqrt(2)


def _envelope(ranges) -> str:
    """Volume do som original em cada instante (1 fora, 0 dentro). Busca em árvore: rápido com 200 trechos."""
    steep = _number(1 / FADE)

    def tree(first: int, last: int) -> str:
        if first == last:
            start, end = ranges[first]
            return f"clip(max(1-(t-({_number(start)}))*{steep},1-({_number(end)}-t)*{steep}),0,1)"
        middle = (first + last) // 2
        return f"if(lt(t,{_number(ranges[middle][1])}),{tree(first, middle)},{tree(middle + 1, last)})"

    return tree(0, len(ranges) - 1)


def audio_filter(ranges, mode: str, rate: int, seconds: float, loudness: float | None = None,
                 tag: str = "cens") -> str:
    """Trecho de filter_complex: use como ``f"[entrada]{trecho}[saida]"``.

    ``rate``: amostragem do som que entra (ele precisa começar no instante zero). Mono e estéreo, sem mudar a
    duração nem a amostragem; a saída sai em ponto flutuante. Não pede arquivos nem entradas extras. Com muitos
    trechos o texto passa de 12 000 letras (uns 90 por trecho, 200 trechos = cerca de 16 000): grave o filtro em
    arquivo (``-/filter_complex``), como o reels_cut já faz. ``tag`` diferencia os rótulos internos.
    """
    if mode not in MODES:
        raise ValueError(f"Modo desconhecido: {mode}")
    ranges = _clean(ranges, rate, seconds)
    if not ranges:
        return "anull"
    n = tag
    gain = f"aeval=exprs='{_envelope(ranges)}':c=same"
    if mode == "silencio":
        return f"asplit[{n}a][{n}b];[{n}b]{gain}[{n}g];[{n}a][{n}g]amultiply"
    if mode == "bip":
        tone = f"(1-val(0))*{_bip_peak(loudness):.8f}*sin(2*PI*{_number(TONE)}*t)"
        return (f"asplit[{n}a][{n}b];[{n}b]{gain},asplit[{n}g][{n}h];[{n}a][{n}g]amultiply[{n}d];"
                f"[{n}h]aeval=exprs='{tone}':c=same[{n}t];[{n}d][{n}t]amix=inputs=2:normalize=0:duration=first")
    low = f"lowpass=f={_number(LOWPASS)}:t=q:w={LOWPASS_Q}"
    return (f"aformat=sample_fmts=dblp,asplit=3[{n}a][{n}b][{n}c];"
            f"[{n}b]{gain},asplit[{n}g][{n}h];[{n}a][{n}g]amultiply[{n}d];"
            f"[{n}h]aeval=exprs='(1-val(0))*{MUFFLED}':c=same[{n}i];[{n}c]{low},{low}[{n}l];"
            f"[{n}l][{n}i]amultiply[{n}m];[{n}d][{n}m]amix=inputs=2:normalize=0:duration=first")


@lru_cache(maxsize=8)
def _impulse(rate: int) -> np.ndarray:
    """Resposta dos dois passa-baixas do FFmpeg em série, para o numpy dar o mesmo resultado."""
    w = 2 * math.pi * LOWPASS / rate
    alpha, cos = math.sin(w) / (2 * LOWPASS_Q), math.cos(w)
    a0 = 1 + alpha
    b0, b1, a1, a2 = (1 - cos) / 2 / a0, (1 - cos) / a0, -2 * cos / a0, (1 - alpha) / a0
    signal = [1.0] + [0.0] * (rate // 5 - 1)
    for _ in range(2):
        x1 = x2 = y1 = y2 = 0.0
        out = []
        for x in signal:
            y = b0 * x + b1 * x1 + b0 * x2 - a1 * y1 - a2 * y2
            x1, x2, y1, y2 = x, x1, y, y1
            out.append(y)
        signal = out
    return np.array(signal)


def _speech_level(sound: np.ndarray, rate: int) -> float | None:
    """Volume (dBFS) só dos momentos com fala: as pausas não puxam para baixo."""
    size = max(1, rate // 50)
    count = len(sound) // size
    if not count:
        return None
    power = np.mean(sound[:count * size].reshape(count, size).astype(np.float64) ** 2, axis=1)
    loud = power[power > max(power.max() * 1e-3, 1e-7)]
    return float(10 * np.log10(loud.mean())) if len(loud) else None


def apply_wav(source_wav, target_wav, ranges, mode: str, loudness: float | None = None) -> None:
    """O mesmo resultado do ``audio_filter`` num WAV de 16 bits (prévia). Fora dos trechos, amostras iguais.

    ``loudness`` None: mede no próprio WAV. Passe o mesmo valor dado ao ``audio_filter``.
    """
    if mode not in MODES:
        raise ValueError(f"Modo desconhecido: {mode}")
    if Path(source_wav).resolve() == Path(target_wav).resolve():
        raise ValueError("Grave a prévia em outro arquivo.")
    with wave.open(str(source_wav), "rb") as source:
        params = source.getparams()
        if params.sampwidth != 2:
            raise ValueError("A prévia precisa de um WAV de 16 bits.")
        data = np.frombuffer(source.readframes(params.nframes), "<i2").reshape(-1, params.nchannels).copy()
    rate, total = params.framerate, len(data)
    original = data / 32768.0
    ranges = _clean(ranges, rate, total / rate)
    if ranges and mode == "bip" and loudness is None:
        loudness = _speech_level(original.mean(axis=1), rate)
    for start, end in ranges:
        first, last = max(0, round(start * rate)), min(total, round(end * rate) + 1)
        time = np.arange(first, last) / rate
        gain = np.clip(np.maximum(1 - (time - start) / FADE, 1 - (end - time) / FADE), 0, 1)[:, None]
        made = original[first:last] * gain
        if mode == "bip":
            made += (1 - gain) * (_bip_peak(loudness) * np.sin(2 * np.pi * TONE * time))[:, None]
        elif mode == "abafado":
            impulse = _impulse(rate)
            lead = min(first, len(impulse))
            chunk = original[first - lead:last]
            length = 1 << (len(chunk) + len(impulse)).bit_length()
            low = np.fft.irfft(np.fft.rfft(chunk, length, axis=0) * np.fft.rfft(impulse, length)[:, None],
                               length, axis=0)[lead:len(chunk)]
            made += (1 - gain) * MUFFLED * low
        data[first:last] = np.clip(np.rint(made * 32768), -32768, 32767).astype("<i2")
    with wave.open(str(target_wav), "wb") as out:
        out.setparams(params)
        out.writeframes(data.tobytes())


def measure(path, ranges=(), ffmpeg=None) -> float | None:
    """Volume da fala em dBFS (nos ``ranges``, ou no arquivo todo), para o bip. None se não houver som."""
    ffmpeg = ffmpeg or Path(__file__).resolve().parent.parent / "Ferramentas" / "ffmpeg" / "ffmpeg.exe"
    rate = 16000
    done = subprocess.run([str(ffmpeg), "-v", "error", "-nostdin", "-i", str(path), "-map", "0:a:0?", "-ac", "1",
                           "-ar", str(rate), "-f", "f32le", "-"], capture_output=True,
                          creationflags=0x08000000 | 0x00004000 if hasattr(subprocess, "STARTUPINFO") else 0)
    if done.returncode or not done.stdout:
        return None
    sound = np.frombuffer(done.stdout, "<f4")
    chosen = [sound[max(0, round(a * rate)):max(0, round(b * rate))] for a, b in ranges]
    if chosen:
        level = _speech_level(np.concatenate(chosen), rate)
        if level is not None:
            return level
    return _speech_level(sound, rate)
