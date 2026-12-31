"""Pausa a edição para a pessoa corrigir o texto da legenda.

O motor grava ``revisar.json`` na pasta combinada e espera ``revisado.json``.
Os tempos nunca mudam aqui: só o texto de cada palavra.
"""

from __future__ import annotations

from difflib import SequenceMatcher
import json
import os
from pathlib import Path
import time

ASK, ANSWER = "revisar.json", "revisado.json"
LINE_WORDS, LINE_LETTERS, LINE_PAUSE = 7, 42, 0.7
MAX_WAIT = 45 * 60.0
MAX_LINE = 400


def caption_lines(clips, words, fps: float) -> list[dict]:
    """Short readable lines, with times as they will appear in the finished Reel."""
    lines, offset = [], 0.0
    for clip in clips:
        current = []

        def close():
            if current:
                first, last = words[current[0]], words[current[-1]]
                lines.append({"words": list(current), "text": " ".join(" ".join(words[i].text.split()) for i in current),
                              "start": round(max(0.0, offset + first.start - clip.start), 2),
                              "end": round(max(0.0, offset + last.end - clip.start), 2)})
                current.clear()

        for index in clip.words:
            if not words[index].text.split():
                continue
            letters = sum(len(words[i].text) + 1 for i in current)
            if current and (len(current) >= LINE_WORDS or letters + len(words[index].text) > LINE_LETTERS
                            or words[index].start - words[current[-1]].end > LINE_PAUSE):
                close()
            current.append(index)
            if words[index].text.rstrip().endswith((".", "?", "!")):
                close()
        close()
        offset += clip.frames / fps
    return lines


def _spread(old: list[str], new: list[str]) -> list[str]:
    """Put new words into the old time slots, keeping unchanged words in place."""
    slots = [[] for _ in old]
    plain = lambda word: word.casefold().strip(".,;:!?…\"'")
    for kind, a, b, c, d in SequenceMatcher(None, [plain(w) for w in old], [plain(w) for w in new], False).get_opcodes():
        if kind == "insert":
            slots[max(0, a - 1)].extend(new[c:d]) if a else slots[0].__setitem__(slice(0, 0), new[c:d])
        else:
            for position, word in enumerate(new[c:d]):
                slots[a + min(position * (b - a) // max(d - c, 1) if d - c > b - a else position, b - a - 1)].append(word)
    return [" ".join(slot) for slot in slots]


def apply_answer(words: list, lines: list[dict], texts: list) -> list:
    from dataclasses import replace

    if len(texts) != len(lines) or any(not isinstance(text, str) or len(text) > MAX_LINE for text in texts):
        raise ValueError("A correção da legenda não corresponde às linhas enviadas.")
    words = list(words)
    for line, text in zip(lines, texts):
        text = " ".join("".join(c if c.isprintable() or c == "\u200d" or "\U000e0020" <= c <= "\U000e007f" else " " for c in text).split())
        if text == line["text"]:
            continue
        indexes = line["words"]
        for index, value in zip(indexes, _spread([words[i].text for i in indexes], text.split())):
            words[index] = replace(words[index], text=value)
    return words


def review(folder: Path, clips, words, fps: float, announce, *, wait: float = MAX_WAIT) -> list:
    """Return corrected words; without an answer keep the transcription."""
    lines = caption_lines(clips, words, fps)
    if not lines:
        return words
    ask, answer = Path(folder) / ASK, Path(folder) / ANSWER
    draft = ask.with_suffix(".tmp")
    draft.write_text(json.dumps({"lines": [{key: line[key] for key in ("text", "start", "end")} for line in lines]},
                                ensure_ascii=False), encoding="utf-8")
    os.replace(draft, ask)
    announce(len(lines))
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if answer.is_file():
            data = json.loads(answer.read_text(encoding="utf-8"))
            return words if data.get("lines") is None else apply_answer(words, lines, data["lines"])
        if not ask.parent.is_dir():
            raise RuntimeError("A edição foi encerrada durante a revisão da legenda.")
        time.sleep(0.2)
    return words


def ask_text(folder: Path, text: str, seconds: float, announce, *, wait: float = MAX_WAIT) -> str:
    """Show an opening caption that may have been misread; no answer keeps it."""
    lines, folder = text.splitlines(), Path(folder)
    draft = (folder / ASK).with_suffix(".tmp")
    draft.write_text(json.dumps({"lines": [{"text": line, "start": 0.0, "end": round(seconds, 2)} for line in lines]},
                                ensure_ascii=False), encoding="utf-8")
    os.replace(draft, folder / ASK)
    announce()
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline and folder.is_dir():
        if (folder / ANSWER).is_file():
            texts = json.loads((folder / ANSWER).read_text(encoding="utf-8")).get("lines")
            if texts is None:
                return text
            return "\n".join(line.strip() for line in texts if isinstance(line, str) and line.strip())[:170]
        time.sleep(0.2)
    return text


def read_request(folder: Path) -> list[dict]:
    """For the window: lines with text, start and end."""
    return json.loads((Path(folder) / ASK).read_text(encoding="utf-8"))["lines"]


def send_answer(folder: Path, texts: list[str] | None) -> None:
    """None keeps the transcription as it is."""
    answer = Path(folder) / ANSWER
    draft = answer.with_suffix(".tmp")
    draft.write_text(json.dumps({"lines": texts}, ensure_ascii=False), encoding="utf-8")
    os.replace(draft, answer)
