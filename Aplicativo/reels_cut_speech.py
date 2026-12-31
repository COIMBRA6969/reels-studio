"""Legenda automática: o Whisper local ouve a fala dos pedaços que ficam.

O reconhecedor roda em outro programa, de prioridade baixa: quando ele termina, a memória (mais de 1 GB)
volta para o Windows. Nada vai para a internet: o programa filho fica sem rede e usa Modelos/small.pt.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from threading import Event
import wave

import reels_cut
import reels_cut_extra as extra
import reels_cut_join as join
import reels_cut_layers as layers

PAUSE = 0.4  # silêncio posto entre os pedaços, para uma frase não grudar na outra


class Cancelled(reels_cut.CutError):
    pass


def model_path(root: Path) -> Path:
    return Path(root) / "Modelos" / "small.pt"


def _python(root: Path) -> str:
    found = Path(root) / "Ferramentas" / "venv" / "Scripts" / "python.exe"
    return str(found) if found.is_file() else sys.executable


def phrases(root: Path, path: Path, pieces, more=(), progress=lambda done: None, cancel: Event | None = None) -> list:
    """Frases faladas nos pedaços que ficam, com os tempos da linha do tempo original."""
    root, cancel = Path(root).resolve(), cancel or Event()
    if not model_path(root).is_file():
        raise reels_cut.CutError("A parte que entende a fala não está instalada (Modelos\\small.pt).")
    sources = reels_cut.sources_of(root, path, more)
    if not any(source.facts["audio"] for source in sources):
        raise reels_cut.CutError("Esse vídeo não tem som para escrever.")
    pieces = reels_cut.clean_pieces(pieces, sources[-1].offset + sources[-1].seconds)
    scratch = root / "Temp"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="corte_", dir=scratch) as folder:
        folder = Path(folder)
        sound = reels_cut.sound_of(root, sources)
        spans, data, at = [], [], 0.0  # (começo no áudio montado, começo no original, duração)
        for start, end in pieces:
            part = sound[round(start * 16000) * 2:round(end * 16000) * 2]
            if len(part) < 3200:
                continue
            spans.append((at, start, len(part) / 32000))
            data += [part, b"\0" * (round(PAUSE * 16000) * 2)]
            at += len(part) / 32000 + PAUSE
        del sound
        if not spans:
            return []
        with wave.open(str(folder / "fala.wav"), "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(16000)
            out.writeframes(b"".join(data))
        del data
        words = _listen(root, folder, progress, cancel)
    placed = []
    for start, end, word in words:
        middle = (start + end) / 2
        for begin, original, length in spans:
            if begin - PAUSE / 2 <= middle < begin + length + PAUSE / 2:
                first = original + min(max(0.0, start - begin), length - 0.05)
                placed.append((first, original + min(max(0.05, end - begin), length), word))
                break
    borders = [start for start, _ in pieces] + [source.offset for source in sources[1:]]
    return layers.group(placed, borders)


def _listen(root: Path, folder: Path, progress, cancel: Event) -> list:
    environment = dict(os.environ, MIMALLOC_PURGE_DELAY="0", OPENBLAS_NUM_THREADS="1",
                       OMP_NUM_THREADS=str(min(4, extra.CORES)), PYTHONUTF8="1")
    command = [_python(root), "-B", "-u", str(Path(__file__).resolve()), str(model_path(root)),
               str(folder / "fala.wav"), str(folder / "fala.json")]
    with open(folder / "erros.txt", "wb") as errors:
        process = extra.start(command, env=environment, cwd=str(folder), stdout=subprocess.PIPE, stderr=errors)
        try:
            from threading import Thread

            def watch():  # cancelar vale mesmo enquanto o programa filho não diz nada
                while process.poll() is None:
                    if cancel.wait(0.2):
                        process.kill()
                        return

            Thread(target=watch, daemon=True).start()
            for line in process.stdout:
                found = re.match(rb"progresso (\d+)", line)
                if found:
                    progress(min(100, int(found[1])) / 100)
            code = process.wait(timeout=60)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            process.stdout.close()
    if cancel.is_set():
        raise Cancelled("Parei de escrever a legenda.")
    if code:
        detail = (folder / "erros.txt").read_text("utf-8", "replace")[-1500:]
        message = ("Faltou memória para ouvir o vídeo. Feche outros programas e tente de novo."
                   if "memory" in detail.lower() else "Não consegui escrever a legenda. Tente de novo.")
        raise reels_cut.CutError(message) from RuntimeError(detail)
    return [tuple(item) for item in json.loads((folder / "fala.json").read_text("utf-8"))]


def _worker(model: str, sound: str, target: str) -> None:
    """Roda no programa filho."""
    import socket

    def blocked(*_args, **_kwargs):
        raise RuntimeError("Rede desativada no reconhecedor de fala local.")

    socket.socket.connect = blocked
    socket.socket.connect_ex = blocked
    socket.getaddrinfo = blocked
    import numpy as np
    import torch
    import whisper
    import whisper.transcribe
    import tqdm

    class Report(tqdm.tqdm):  # o andamento sai como linhas simples
        def update(self, amount=1):
            self.done = getattr(self, "done", 0) + amount
            print(f"progresso {int(100 * self.done / max(1, self.total))}", flush=True)

    sys.modules["whisper.transcribe"].tqdm.tqdm = Report
    torch.set_num_threads(int(os.environ.get("OMP_NUM_THREADS", "2")))
    with wave.open(sound, "rb") as audio:
        samples = np.frombuffer(audio.readframes(audio.getnframes()), np.int16).astype(np.float32) / 32768
    result = whisper.load_model(model, device="cpu").transcribe(
        samples, language="pt", task="transcribe", word_timestamps=True, fp16=False, verbose=False,
        condition_on_previous_text=False, hallucination_silence_threshold=1.0)
    words = []
    for segment in result.get("segments", []):
        if segment.get("no_speech_prob", 0) > 0.6 and segment.get("avg_logprob", 0) < -0.8:
            continue  # quase certeza de que não era fala
        for word in segment.get("words", []):
            text = str(word.get("word", "")).strip()
            if text:
                words.append([round(float(word["start"]), 3), round(float(word["end"]), 3), text])
    Path(target).write_text(json.dumps(words, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    _worker(*sys.argv[1:4])
