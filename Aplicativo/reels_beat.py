#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Detecta batidas localmente e projeta os loops reais da trilha.

CLI: python reels_beat.py AUDIO.wav DURACAO_DA_SAIDA
stdout: somente uma lista JSON de segundos. Diagnosticos ficam no stderr.
Dependencia de analise: librosa==0.11.0, em ambiente Python separado.

Analisa no maximo os primeiros 120s do WAV, com teto de 30min de timeline.
Nao inventa batidas na cauda nao analisada de uma trilha maior que 120s.
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import sys
import wave


MAX_SOURCE_SECONDS = 120.0
MAX_TIMELINE_SECONDS = 1800.0
MAX_EVENTS = 50000
ANALYSIS_SAMPLE_RATE = 22050
HOP_LENGTH = 512


def timeline_limit(value) -> float:
    """Validate before importing any scientific/audio dependency."""
    if isinstance(value, bool):
        raise ValueError("A duracao deve ser um numero finito nao negativo.")
    result = float(value)
    if not math.isfinite(result) or result < 0:
        raise ValueError("A duracao deve ser um numero finito nao negativo.")
    return min(result, MAX_TIMELINE_SECONDS)


def expand_beats(beats, source_duration: float, max_duration: float, *,
                 analyzed_duration: float | None = None) -> list[float]:
    """Pure logic: sanitize, de-duplicate, then repeat at the true WAV period.

    If only the first 120s of a 180s song were analyzed, each 180s loop has
    detections in its first 120s only. Missing coverage never becomes a fake
    120-second music loop. The output may include a beat exactly at the end.
    """
    limit = timeline_limit(max_duration)
    if isinstance(source_duration, bool):
        raise ValueError("A duracao da trilha deve ser positiva e finita.")
    period = float(source_duration)
    if not math.isfinite(period) or period <= 0:
        raise ValueError("A duracao da trilha deve ser positiva e finita.")
    if limit == 0:
        return []
    analyzed = period if analyzed_duration is None else float(analyzed_duration)
    if not math.isfinite(analyzed) or analyzed <= 0:
        return []
    analyzed = min(period, analyzed)
    cleaned = []
    for candidate in beats:
        if isinstance(candidate, (str, bytes, bool)):
            continue
        try:
            second = float(candidate)
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(second) and 0 <= second < analyzed:
            cleaned.append(second)
    cleaned.sort()
    unique = []
    for second in cleaned:
        if not unique or second - unique[-1] > 1e-6:
            unique.append(second)
    if not unique:
        return []
    # Protect against malformed tiny source periods or implausibly dense data.
    # A normal 30min track at 480BPM has only 14,400 beat events.
    estimated = sum(max(0, math.floor((limit - beat) / period + 1e-9) + 1)
                    for beat in unique if beat <= limit + 1e-9)
    if estimated > MAX_EVENTS:
        raise ValueError("Densidade de batidas excessiva; ajuste musical ignorado.")
    answer = []
    cycles = math.floor(limit / period + 1e-9) + 1
    for cycle in range(cycles):
        offset = cycle * period
        for beat in unique:
            second = offset + beat
            if second > limit + 1e-9:
                break
            rounded = min(limit, round(second, 6))
            if not answer or rounded > answer[-1]:
                answer.append(rounded)
    return answer


def _source_duration(path: Path) -> float:
    try:
        with wave.open(str(path), "rb") as source:
            return source.getnframes() / source.getframerate()
    except (wave.Error, EOFError):
        # SoundFile also accepts float PCM, RF64 and WAVE_FORMAT_EXTENSIBLE.
        import soundfile

        info = soundfile.info(str(path))
        return info.frames / info.samplerate


def _pcm_is_silent(path: Path, seconds: float) -> bool:
    """Fast path for real PCM silence; needs no librosa, numpy or audioop."""
    try:
        with wave.open(str(path), "rb") as source:
            width = source.getsampwidth()
            if source.getcomptype() != "NONE" or width not in (1, 2, 3, 4):
                return False
            remaining = min(source.getnframes(), math.ceil(seconds * source.getframerate()))
            while remaining > 0:
                count = min(65536, remaining)
                data = source.readframes(count)
                if not data:
                    return False
                if width == 1:
                    if data.count(b"\x80") != len(data):
                        return False
                elif any(data):
                    return False
                received = len(data) // (width * source.getnchannels())
                if received == 0:
                    return False
                remaining -= received
            return True
    except (wave.Error, EOFError):
        return False


def analyze_beats(path: Path, max_duration: float) -> list[float]:
    """No network or subprocesses: read a bounded local WAV and track beats."""
    limit = timeline_limit(max_duration)
    path = Path(path).resolve(strict=True)
    if not path.is_file():
        raise ValueError("O audio deve ser um arquivo WAV local.")
    if limit == 0:
        return []
    period = _source_duration(path)
    if not math.isfinite(period) or period <= 0:
        return []
    analyzed = min(period, MAX_SOURCE_SECONDS, limit)
    if analyzed < 0.1 or _pcm_is_silent(path, analyzed):
        return []

    # Imported only in this helper process; the main editor never imports librosa.
    os.environ.setdefault("NUMBA_NUM_THREADS", "2")
    import librosa
    import numpy as np

    audio, sample_rate = librosa.load(str(path), sr=ANALYSIS_SAMPLE_RATE,
                                     mono=True, duration=analyzed, dtype=np.float32)
    if audio.size == 0:
        return []
    audio = np.nan_to_num(audio, copy=False, nan=0.0, posinf=0.0, neginf=0.0)
    if float(np.max(np.abs(audio))) < 1e-5:
        return []
    _, beats = librosa.beat.beat_track(y=audio, sr=sample_rate, hop_length=HOP_LENGTH,
                                      trim=True, units="time", sparse=True)
    coverage = min(analyzed, audio.size / float(sample_rate))
    return expand_beats(beats, period, limit, analyzed_duration=coverage)


def main(argv=None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    status, result = 0, []
    try:
        if len(arguments) != 2:
            raise ValueError("Uso: python reels_beat.py AUDIO.wav DURACAO_DA_SAIDA")
        result = analyze_beats(Path(arguments[0]), timeline_limit(arguments[1]))
    except ImportError:
        print("Analise de batidas indisponivel: instale librosa==0.11.0 no ambiente de audio.", file=sys.stderr)
        status = 1
    except KeyboardInterrupt:
        print("Analise de batidas cancelada.", file=sys.stderr)
        status = 130
    except Exception as exc:
        print(f"Analise de batidas ignorada: {exc}", file=sys.stderr)
        status = 2 if isinstance(exc, (ValueError, FileNotFoundError)) else 1
    print(json.dumps(result, ensure_ascii=True, allow_nan=False, separators=(",", ":")))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
