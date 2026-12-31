"""Voz que lê textos em português, neste computador e sem internet (Supertonic 3, licença OpenRAIL-M).

A tela chama ``speak``; o trabalho pesado roda em outro processo, de prioridade baixa, que devolve a memória ao acabar.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import wave

VOICES = {"F1": "Ana", "F2": "Bia", "F3": "Clara", "F4": "Duda", "F5": "Elisa",
          "M1": "André", "M2": "Bruno", "M3": "Caio", "M4": "Davi", "M5": "Enzo"}
MOST = 5000  # letras por vez
FILES = ("duration_predictor.onnx", "text_encoder.onnx", "vector_estimator.onnx", "vocoder.onnx", "unicode_indexer.json", "tts.json")


class VoiceError(RuntimeError):
    """Mensagem pronta para a pessoa ler."""


def folder(root: Path) -> Path:
    return Path(root) / "Modelos" / "voz"


def ready(root: Path) -> bool:
    return all((folder(root) / name).is_file() for name in (*FILES, "F1.json"))


# ---------------------------------------------------------------- texto
_ONES = ("zero um dois três quatro cinco seis sete oito nove dez onze doze treze quatorze quinze dezesseis dezessete "
         "dezoito dezenove").split()
_TENS = "x x vinte trinta quarenta cinquenta sessenta setenta oitenta noventa".split()
_HUNDREDS = "x cento duzentos trezentos quatrocentos quinhentos seiscentos setecentos oitocentos novecentos".split()


def number(value: int) -> str:
    if value < 20:
        return _ONES[value]
    if value < 100:
        return _TENS[value // 10] + (f" e {_ONES[value % 10]}" if value % 10 else "")
    if value == 100:
        return "cem"
    if value < 1000:
        return _HUNDREDS[value // 100] + (f" e {number(value % 100)}" if value % 100 else "")
    for size, one, many in ((10 ** 9, "um bilhão", "bilhões"), (10 ** 6, "um milhão", "milhões"), (1000, "mil", "mil")):
        if value >= size:
            high, low = divmod(value, size)
            head = one if high == 1 else f"{number(high)} {many}"
            if not low:
                return head
            return f"{head} e {number(low)}" if low <= 100 or (low < 1000 and low % 100 == 0) else f"{head} {number(low)}"
    raise ValueError(value)


def _figure(text: str) -> str:
    """"1.500,75" por extenso."""
    whole, _comma, part = text.replace(".", "").partition(",")
    if len(whole) > 12:
        return " ".join(_ONES[int(item)] for item in whole)
    said = number(int(whole))
    if part:
        said += " vírgula " + (number(int(part)) if part[0] != "0" and len(part) < 3 else " ".join(_ONES[int(item)] for item in part))
    return said


def _money(match) -> str:
    whole, _comma, cents = match[1].replace(".", "").partition(",")
    big, small = int(whole), int((cents + "0")[:2]) if cents else 0
    said = [f"{number(big)} {'real' if big == 1 else 'de reais' if big >= 10 ** 6 and big % 10 ** 6 == 0 else 'reais'}"] if big or not small else []
    if small:
        said.append(f"{number(small)} {'centavo' if small == 1 else 'centavos'}")
    return " e ".join(said)


_NUMBER = r"\d{1,3}(?:\.\d{3})+(?:,\d+)?|\d+(?:,\d+)?"
_WORDS = {"vc": "você", "vcs": "vocês", "pq": "porque", "tb": "também", "tbm": "também", "q": "que", "blz": "beleza", "mt": "muito",
          "mto": "muito", "hj": "hoje", "dr.": "doutor", "dra.": "doutora", "sr.": "senhor", "sra.": "senhora", "nº": "número",
          "km": "quilômetros", "kg": "quilos", "obs": "observação"}


def spoken(text: str) -> str:
    """O texto como se fala: sem emoji, link nem hashtag, e com números, dinheiro e horas por extenso."""
    text = re.sub(r"https?://\S+|www\.\S+", " ", text)
    text = re.sub(r"[@#](\w+)", r"\1", text)
    text = re.sub("[\u200d\u2190-\u21ff\u2300-\u27bf\u2b00-\u2bff\ufe00-\ufe0f\U0001f000-\U0001ffff*_~^<>\\[\\]|\\\\]", " ", text)
    text = re.sub(rf"R\$\s*({_NUMBER})", _money, text)
    text = re.sub(r"\b(\d{1,2})(?:h|:)(\d{2})\b(?:h|min)?", lambda m: f"{number(int(m[1]))} e {number(int(m[2]))}" if int(m[2])
                  else f"{number(int(m[1]))} horas", text)
    text = re.sub(r"\b(\d{1,2})\s?h\b", lambda m: f"{number(int(m[1]))} horas", text)
    text = re.sub(rf"({_NUMBER})\s?%", lambda m: f"{_figure(m[1])} por cento", text)
    text = re.sub(r"\b(\d{1,2})[ºo°](?=\W|$)", lambda m: {1: "primeiro", 2: "segundo", 3: "terceiro", 4: "quarto", 5: "quinto"}.get(
        int(m[1]), number(int(m[1]))), text)
    text = re.sub(_NUMBER, lambda m: _figure(m[0]), text)
    text = re.sub(r"[^\W\d_]+\.?|nº", lambda m: _WORDS.get(m[0].casefold(), _WORDS.get(m[0].rstrip(".").casefold(), "") + "." * m[0].endswith(".")
                  if m[0].rstrip(".").casefold() in _WORDS else m[0]), text)
    text = text.replace("&", " e ").replace("+", " mais ").replace("=", " igual a ").replace("/", " ")
    text = re.sub(r"[–—]", ", ", text).replace("…", ".").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+([,.!?;:])", r"\1", re.sub(r"[ \t]+", " ", text)).strip()


def pieces(text: str, most: int = 220) -> list[tuple[str, float]]:
    """(frase, pausa depois). Frases curtas seguidas vão juntas, para a fala não ficar picada."""
    found = []
    for paragraph in filter(None, (item.strip() for item in re.split(r"\n+", text))):
        line = ""
        for sentence in re.split(r"(?<=[.!?])\s+", paragraph):
            while len(sentence) > most:  # frase enorme: parte na vírgula ou no espaço
                cut = max(sentence.rfind(", ", 0, most) + 1, 0) or sentence.rfind(" ", 0, most)
                cut = cut if cut > 0 else most
                if line:
                    found.append((line, .22))
                    line = ""
                found.append((sentence[:cut].strip(), .12))
                sentence = sentence[cut:].strip()
            if line and len(line) + len(sentence) >= most:
                found.append((line, .22))
                line = ""
            line = f"{line} {sentence}".strip()
        if line:
            found.append((line, .42))
    return [(item, pause) for item, pause in found if re.search(r"\w", item)]


# ---------------------------------------------------------------- chamada pela tela
def speak(root: Path, items, voice: str, speed: float = 1.0, *, progress=lambda value: None, started=lambda process: None):
    """Lê cada ``(texto, arquivo.wav)`` e devolve a duração de cada um. ``started`` recebe o processo, para cancelar."""
    items = [(spoken(text), str(target)) for text, target in items]
    if not ready(root):
        raise VoiceError("Falta a voz do programa (pasta Modelos, voz). Instale o Reels Studio de novo.")
    if voice not in VOICES or not items or not any(re.search(r"\w", text) for text, _target in items):
        raise VoiceError("Escreva o texto que a voz vai ler.")
    if sum(len(text) for text, _target in items) > MOST * 2:
        raise VoiceError("O texto está muito grande. Divida em partes menores.")
    python = Path(root) / "Ferramentas" / "plugins" / "audio" / "Scripts" / "python.exe"
    scratch = Path(root) / "Temp"
    scratch.mkdir(exist_ok=True)
    handle, name = tempfile.mkstemp(prefix="voz_", suffix=".json", dir=scratch)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as output:
            json.dump({"modelos": str(folder(root)), "voz": voice, "velocidade": min(1.6, max(.7, speed)), "itens": items}, output)
        process = subprocess.Popen([str(python), "-X", "utf8", str(Path(__file__).resolve()), name], stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                                   creationflags=0x08000000 | 0x00004000,  # sem janela, prioridade baixa
                                   env={**os.environ, "OPENBLAS_NUM_THREADS": "1", "MIMALLOC_PURGE_DELAY": "0"})
        started(process)
        lengths = None
        for line in process.stdout:
            if line.startswith("P "):
                progress(float(line[2:]))
            elif line.startswith("OK "):
                lengths = json.loads(line[3:])
        error = process.stderr.read()
        process.wait()
        if lengths is None:
            raise VoiceError("A voz não conseguiu ler este texto. Feche outros programas e tente de novo.") from RuntimeError(error[-1500:])
        return lengths
    finally:
        Path(name).unlink(missing_ok=True)


# ---------------------------------------------------------------- processo separado
def _work(job: dict) -> None:
    from unicodedata import normalize
    import numpy as np
    import onnxruntime as ort

    base = Path(job["modelos"])
    options = ort.SessionOptions()
    options.intra_op_num_threads = max(2, min(6, (os.cpu_count() or 4) // 2))
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    options.enable_cpu_mem_arena = False
    length, encoder, estimator, vocoder = (ort.InferenceSession(str(base / name), options, providers=["CPUExecutionProvider"])
                                           for name in FILES[:4])
    index = json.loads((base / FILES[4]).read_text(encoding="utf-8"))
    config = json.loads((base / FILES[5]).read_text(encoding="utf-8"))
    rate, factor = config["ae"]["sample_rate"], config["ttl"]["chunk_compress_factor"]
    chunk, depth = config["ae"]["base_chunk_size"] * factor, config["ttl"]["latent_dim"] * factor
    style = json.loads((base / (job["voz"] + ".json")).read_text(encoding="utf-8"))
    ttl, dp = (np.array(style[name]["data"], np.float32).reshape(1, *style[name]["dims"][1:]) for name in ("style_ttl", "style_dp"))
    chance, steps = np.random.default_rng(7), 10  # mesma frase, mesma leitura

    def say(text: str):
        text = normalize("NFKD", text)
        text = f"<pt>{text if text[-1] in '.!?;:,' else text + '.'}</pt>"
        codes = [index[ord(char)] for char in text if ord(char) < len(index) and index[ord(char)] >= 0]
        ids, mask = np.array([codes], np.int64), np.ones((1, 1, len(codes)), np.float32)
        seconds = length.run(None, {"text_ids": ids, "style_dp": dp, "text_mask": mask})[0] / job["velocidade"]
        words = encoder.run(None, {"text_ids": ids, "style_ttl": ttl, "text_mask": mask})[0]
        frames = int(np.ceil(float(seconds[0]) * rate / chunk))
        sound, lit = chance.standard_normal((1, depth, frames)).astype(np.float32), np.ones((1, 1, frames), np.float32)
        for step in range(steps):
            sound = estimator.run(None, {"noisy_latent": sound, "text_emb": words, "style_ttl": ttl, "text_mask": mask, "latent_mask": lit,
                                         "current_step": np.array([step], np.float32), "total_step": np.array([steps], np.float32)})[0]
        return vocoder.run(None, {"latent": sound})[0].reshape(-1)[:int(float(seconds[0]) * rate)]

    plans = [(pieces(text), target) for text, target in job["itens"]]
    total, done, lengths = sum(len(piece) for plan, _ in plans for piece, _pause in plan) or 1, 0, []
    for plan, target in plans:
        parts = []
        for piece, pause in plan:
            made = say(piece)
            loud = np.flatnonzero(np.abs(made) > .008)  # tira o silêncio das pontas; a pausa é nossa
            if len(loud):
                made = made[max(0, loud[0] - rate // 40):loud[-1] + rate // 16].copy()
            edge = min(len(made) // 2, rate // 100)
            made[:edge] *= np.linspace(0, 1, edge)
            made[len(made) - edge:] *= np.linspace(1, 0, edge)
            parts += [made, np.zeros(round(rate * pause / job["velocidade"]), np.float32)]
            done += len(piece)
            print(f"P {done / total:.3f}", flush=True)
        sound = np.concatenate(parts[:-1]) if parts else np.zeros(1, np.float32)
        active = np.abs(sound) > .01
        level = float(np.sqrt(np.mean(sound[active] ** 2))) if active.any() else 1
        sound = np.tanh(sound * min(8, .13 / level) * 1.0)  # volume de fala parecido entre as vozes, sem estourar
        with wave.open(target, "wb") as output:
            output.setnchannels(1)
            output.setsampwidth(2)
            output.setframerate(rate)
            output.writeframes((sound * 32000).astype("<i2").tobytes())
        lengths.append(len(sound) / rate)
    print("OK " + json.dumps(lengths), flush=True)


if __name__ == "__main__":
    _work(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")))
