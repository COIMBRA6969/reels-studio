#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DeepFilterNet local para voz, com compensacao de atraso e duracao exata.

Requer o executavel oficial isolado em
root/Ferramentas/plugins/denoise/deep-filter.exe. O binario oficial v0.5.6
inclui o modelo DeepFilterNet3 e nao baixa modelos nem envia audio.

O CLI Rust remove o atraso inicial com -D, mas nao descarrega a cauda do
filtro. Por isso acrescentamos silencio ANTES da limpeza e cortamos a saida
compensada para exatamente N amostras, sem deslocar a origem do arquivo.
Suprime no maximo 12 dB e nao ativa o pos-filtro agressivo.
"""
from __future__ import annotations

from collections.abc import Callable
from fractions import Fraction
from functools import lru_cache
import json
import os
from pathlib import Path
import subprocess
import tempfile


SAMPLE_RATE = 48000
TAIL_SAMPLES = SAMPLE_RATE
ATTENUATION_DB = 12


def _run(command: list[str], *, cwd: Path | None = None) -> str:
    options = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    process = subprocess.Popen(command, cwd=cwd, stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               encoding="utf-8", errors="replace", **options)
    try:
        out, err = process.communicate(timeout=14400)
    except BaseException:
        process.kill()
        process.communicate()
        raise
    if process.returncode:
        raise RuntimeError(f"{Path(command[0]).name} falhou na limpeza de voz "
                           f"(codigo {process.returncode}):\n{err[-8000:]}")
    return out + err


@lru_cache(maxsize=8)
def check_install(root: Path) -> Path:
    binary = Path(root) / "Ferramentas" / "plugins" / "denoise" / "deep-filter.exe"
    if not binary.is_file():
        raise FileNotFoundError("DeepFilterNet local nao encontrado. Instale a ferramenta de reduzir ruido.")
    help_text = _run([str(binary), "--help"])
    if not all(option in help_text for option in ("--compensate-delay", "--atten-lim-db", "--output-dir")):
        raise RuntimeError("O executavel DeepFilterNet instalado nao possui os parametros de sincronismo esperados.")
    return binary


def _ffmpeg(binary: str, args: list[str], *, cwd: Path) -> None:
    _run([str(binary), "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
          "-filter_threads", "2", *args], cwd=cwd)


def wav_info(inspector: str, source: Path) -> tuple[int, int]:
    data = json.loads(_run([str(inspector), "-v", "error", "-select_streams", "a:0",
                           "-show_entries", "stream=sample_rate,channels,duration_ts,time_base",
                           "-of", "json", str(source)]))
    try:
        audio = data["streams"][0]
        rate, channels = int(audio["sample_rate"]), int(audio["channels"])
        exact = int(audio["duration_ts"]) * Fraction(audio["time_base"]) * rate
    except (KeyError, IndexError, TypeError, ValueError, ZeroDivisionError) as exc:
        raise ValueError("Nao foi possivel medir o numero exato de amostras do WAV de voz.") from exc
    if rate != SAMPLE_RATE or channels < 1 or exact.denominator != 1 or exact <= 0:
        raise ValueError("WAV de voz invalido; a limpeza requer PCM de 48 kHz e duracao exata.")
    return int(exact), channels


def clean_audio(root: Path, source: Path, destination: Path, encoder: str,
                inspector: str, report: Callable[[str], None] | None = None) -> Path:
    """Limpa audio/video local sem alterar canais, origem ou numero de amostras."""
    source, destination = Path(source).resolve(strict=True), Path(destination).resolve()
    if destination == source:
        raise ValueError("A limpeza deve escrever em um temporario diferente da entrada.")
    if not source.is_file() or not destination.parent.is_dir() or str(source).startswith("\\\\"):
        raise ValueError("Use uma entrada local e uma pasta temporaria de saida existente.")
    binary = check_install(Path(root).resolve())
    with tempfile.TemporaryDirectory(prefix="denoise_", dir=destination.parent) as temporary:
        work = Path(temporary).resolve()
        if work.parent != destination.parent:
            raise ValueError("A limpeza deve permanecer na pasta temporaria da montagem.")
        raw, padded, output = work / "original.wav", work / "entrada.wav", work / "out"
        # first_pts=0 usa a mesma origem da transcricao e dos seeks do video,
        # preservando inclusive um eventual atraso inicial da pista de audio.
        _ffmpeg(encoder, ["-protocol_whitelist", "file,pipe", "-i", str(source),
                          "-map", "0:a:0", "-vn", "-sn", "-dn",
                          "-af", f"aresample={SAMPLE_RATE}:async=1:first_pts=0",
                          "-c:a", "pcm_s16le", "-ar", str(SAMPLE_RATE), str(raw)], cwd=work)
        samples, channels = wav_info(inspector, raw)
        _ffmpeg(encoder, ["-i", str(raw), "-af", f"apad=whole_len={samples + TAIL_SAMPLES},asetpts=N/SR/TB",
                          "-c:a", "pcm_s16le", "-ar", str(SAMPLE_RATE), str(padded)], cwd=work)
        if report is not None:
            report(f"Reduzindo ruido... {source.name}")
        # Uma entrada por processo isola o estado recorrente entre takes.
        # O CLI Rust mantem o basename, ao contrario da interface Python.
        _run([str(binary), "--compensate-delay", "--atten-lim-db", str(ATTENUATION_DB),
              "--output-dir", str(output), str(padded)], cwd=work)
        enhanced = output / padded.name
        if not enhanced.is_file():
            raise RuntimeError("DeepFilterNet nao produziu o WAV de voz esperado.")
        enhanced_samples, enhanced_channels = wav_info(inspector, enhanced)
        if enhanced_channels != channels or enhanced_samples < samples:
            raise RuntimeError("A limpeza alterou os canais ou nao preservou a cauda completa da voz.")
        final = work / "voz_limpa.wav"
        _ffmpeg(encoder, ["-xerror", "-i", str(enhanced), "-map", "0:a:0",
                          "-af", f"atrim=end_sample={samples},asetpts=N/SR/TB",
                          "-c:a", "pcm_s16le", "-ar", str(SAMPLE_RATE), str(final)], cwd=work)
        if wav_info(inspector, final) != (samples, channels):
            raise RuntimeError("A limpeza nao manteve a contagem exata de amostras/canais.")
        final.replace(destination)
    return destination
