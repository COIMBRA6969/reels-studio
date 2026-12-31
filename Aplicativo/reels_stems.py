#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Separacao local de instrumental/vocais, em processo Python isolado.

API do aplicativo:
    instrumental, vocais = separate(root, arquivo_local, report)

Ferramentas: root/Ferramentas/ffmpeg/{ffmpeg,ffprobe}.exe e
root/Ferramentas/plugins/audio/Scripts/python.exe (Python 3.11 x64).
Versao prevista: audio-separator[cpu]==0.49.1. A instalacao/pre-carga e feita
separadamente. Este modulo nunca instala pacotes, baixa modelos ou envia audio.

Cache obrigatorio em root/Modelos/audio-separator:
  UVR-MDX-NET-Inst_HQ_3.onnx, download_checks.json,
  mdx_model_data.json e vr_model_data.json.

Pre-carga oficial, somente na instalacao com acesso a internet:
  audio-separator --model_filename UVR-MDX-NET-Inst_HQ_3.onnx --model_file_dir D:\\Reels\\Modelos\\audio-separator --download_model_only

Modelo UVR publico:
https://github.com/TRvlvr/model_repo/releases/download/all_public_uvr_models/UVR-MDX-NET-Inst_HQ_3.onnx
Checksum publicado no pacote audio-separator v0.49.1:
https://github.com/nomadkaraoke/python-audio-separator/blob/v0.49.1/audio_separator/model-checksums.json

Os WAVs sao publicados juntos por rename de uma pasta, com nome unico em
root/Trilhas. A entrada permanece intacta. A separacao e estimada por modelo;
nao garante recuperar perfeitamente uma gravacao original.
"""

from __future__ import annotations

import argparse
from collections import deque
from collections.abc import Callable
import contextlib
import hashlib
from importlib import metadata
import json
import logging
import os
from pathlib import Path
import queue
import re
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from uuid import uuid4
import wave


SEPARATOR_VERSION = "0.49.1"
MODEL_FILENAME = "UVR-MDX-NET-Inst_HQ_3.onnx"
MODEL_SHA256 = "317554b07fe1ea5279a77f2b1520a41ea4b93432560c4ffd08792c30fddf9adc"
CACHE_JSONS = ("download_checks.json", "mdx_model_data.json", "vr_model_data.json")
SAMPLE_RATE = 44100
LOG = logging.getLogger("reels.stems")


def _emit(report: Callable[[str], None], message: str) -> None:
    try:
        report(message)
    except Exception:
        LOG.exception("Nao foi possivel atualizar o progresso da separacao")


def _signature(path: Path) -> tuple[int, int]:
    info = path.stat()
    return info.st_size, info.st_mtime_ns


def _reparse(path: Path) -> bool:
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def _directory(root: Path, name: str) -> Path:
    path = root / name
    if path.exists() and (_reparse(path) or path.resolve().parent != root):
        raise ValueError(f"Use uma pasta local diretamente em {root}: {name}")
    path.mkdir(exist_ok=True)
    return path


def _cache(root: Path) -> Path:
    cache = root / "Modelos" / "audio-separator"
    missing = [name for name in (MODEL_FILENAME, *CACHE_JSONS) if not (cache / name).is_file()]
    if missing:
        raise FileNotFoundError(
            "Cache offline de separacao incompleto: " + ", ".join(missing)
            + ". Prepare o plugin e os modelos antes de usar esta funcao. Nenhum download foi iniciado.")
    tables = {}
    for name in CACHE_JSONS:
        try:
            tables[name] = json.loads((cache / name).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            raise ValueError(f"Metadados offline invalidos: {name}") from exc
        if not isinstance(tables[name], dict):
            raise ValueError(f"Metadados offline invalidos: {name}")
    public_models = tables["download_checks.json"].get("mdx_download_list", {})
    if not isinstance(public_models, dict) or MODEL_FILENAME not in public_models.values():
        raise ValueError(f"O catalogo offline nao identifica o modelo publico {MODEL_FILENAME}.")
    model = cache / MODEL_FILENAME
    digest = hashlib.sha256()
    with model.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    if digest.hexdigest() != MODEL_SHA256:
        raise ValueError("O modelo de separacao esta incompleto ou seu SHA-256 nao confere. Repare o cache na instalacao.")
    # UVR identifica os parametros pelo MD5 dos ultimos 10.240.000 bytes.
    with model.open("rb") as handle:
        handle.seek(max(0, model.stat().st_size - 10240000))
        model_hash = hashlib.md5(handle.read()).hexdigest()
    if model_hash not in tables["mdx_model_data.json"]:
        raise ValueError("Os metadados MDX offline nao contem os parametros deste modelo.")
    return cache


def _environment(root: Path, work: Path) -> dict[str, str]:
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    env["PATH"] = str(root / "Ferramentas" / "ffmpeg") + os.pathsep + env.get("PATH", "")
    env.update({
        "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8", "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1", "CUDA_VISIBLE_DEVICES": "-1",
        "HF_HUB_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1", "TRANSFORMERS_OFFLINE": "1",
        "DO_NOT_TRACK": "1", "OMP_NUM_THREADS": "4", "MKL_NUM_THREADS": "4",
        "AUDIO_SEPARATOR_MODEL_DIR": str(root / "Modelos" / "audio-separator"),
    })
    for key, child in {
        "TEMP": "tmp", "TMP": "tmp", "TMPDIR": "tmp", "XDG_CACHE_HOME": "cache",
        "NUMBA_CACHE_DIR": "numba", "MPLCONFIGDIR": "matplotlib", "TORCH_HOME": "torch",
        "HF_HOME": "huggingface",
    }.items():
        destination = work / child
        destination.mkdir(exist_ok=True)
        env[key] = str(destination)
    return env


def _run(command: list[str], *, cwd: Path, env: dict[str, str],
         report: Callable[[str], None], log: Path, timeout: float = 21600) -> None:
    """Captura progresso sem travar a GUI; mata o filho se houver falha/timeout."""
    options = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    process = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                               encoding="utf-8", errors="replace", **options)
    messages: queue.Queue[str | None] = queue.Queue()

    def read_output() -> None:
        try:
            assert process.stdout is not None
            for line in process.stdout:
                messages.put(line)
        finally:
            messages.put(None)

    reader = threading.Thread(target=read_output, daemon=True)
    reader.start()
    tail: deque[str] = deque(maxlen=35)
    deadline, finished_output = time.monotonic() + timeout, False
    try:
        with log.open("a", encoding="utf-8") as logfile:
            while not finished_output or process.poll() is None:
                if time.monotonic() > deadline:
                    raise TimeoutError("A separacao excedeu o tempo limite de execucao.")
                try:
                    line = messages.get(timeout=0.2)
                except queue.Empty:
                    continue
                if line is None:
                    finished_output = True
                    continue
                text = line.strip()[:4000]
                if text:
                    logfile.write(text + "\n")
                    logfile.flush()
                    tail.append(text)
                    _emit(report, text)
        code = process.wait()
        if code:
            raise RuntimeError(f"Falha no processamento local (codigo {code}):\n" + "\n".join(tail))
    except BaseException:
        if process.poll() is None:
            process.kill()
        process.wait()
        raise
    finally:
        reader.join(timeout=2)
        if process.stdout is not None:
            process.stdout.close()


def _ffmpeg(binary: Path, arguments: list[str], **kwargs) -> None:
    _run([str(binary), "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
          "-filter_threads", "2", *arguments], **kwargs)


def _wav_frames(path: Path, expected: int | None = None) -> int:
    with wave.open(str(path), "rb") as audio:
        if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (2, 2, SAMPLE_RATE):
            raise ValueError(f"WAV de separacao fora do formato esperado: {path.name}")
        frames = audio.getnframes()
        if frames <= 0 or (expected is not None and frames != expected):
            raise ValueError(f"Duracao invalida no WAV de separacao: {path.name}")
        actual_bytes = 0
        while block := audio.readframes(65536):
            actual_bytes += len(block)
        if actual_bytes != frames * 4:
            raise ValueError(f"WAV de separacao truncado: {path.name}")
        return frames


def separate(root: Path, source: Path, report: Callable[[str], None]) -> tuple[Path, Path | None]:
    """Separa um audio/video local e retorna instrumental e vocais publicados."""
    root, source = Path(root).resolve(strict=True), Path(source).resolve(strict=True)
    if not root.is_dir() or not source.is_file() or str(source).startswith("\\\\"):
        raise ValueError("Selecione um arquivo local de audio ou video.")
    python = root / "Ferramentas" / "plugins" / "audio" / "Scripts" / "python.exe"
    encoder = root / "Ferramentas" / "ffmpeg" / "ffmpeg.exe"
    if not python.is_file() or not encoder.is_file():
        raise FileNotFoundError("O plugin local de separacao ou o FFmpeg ainda nao esta instalado.")
    _emit(report, "Conferindo modelo e cache offline...")
    _cache(root)
    original = _signature(source)
    temp, tracks = _directory(root, "Temp"), _directory(root, "Trilhas")
    with tempfile.TemporaryDirectory(prefix="stems_", dir=temp) as temporary:
        work = Path(temporary).resolve()
        if work.parent != temp.resolve():
            raise ValueError("A pasta temporaria deve permanecer dentro de Reels/Temp.")
        env = _environment(root, work)
        log = work / "Separacao.log"
        common = {"cwd": work, "env": env, "report": report, "log": log}
        decoded = work / "entrada.wav"
        _emit(report, "Extraindo audio local do arquivo selecionado...")
        _ffmpeg(encoder, ["-protocol_whitelist", "file,pipe", "-i", str(source),
                          "-map", "0:a:0", "-vn", "-sn", "-dn", "-af", f"aresample={SAMPLE_RATE},asetpts=N/SR/TB",
                          "-c:a", "pcm_s16le", "-ar", str(SAMPLE_RATE), "-ac", "2", str(decoded)], **common)
        frames = _wav_frames(decoded)
        _emit(report, "Separando instrumental e voz no computador; a CPU pode levar alguns minutos...")
        _run([str(python), "-I", "-B", str(Path(__file__).resolve()), "--worker", "--root", str(root),
              "--work", str(work)], **common)
        data = json.loads((work / "resultado.json").read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("instrumental") != "Instrumental.wav":
            raise ValueError("O plugin nao produziu um instrumental valido.")
        if data.get("vocals") not in {None, "Vocais.wav"}:
            raise ValueError("O plugin retornou um nome de stem inesperado.")
        publish = work / "publicar"
        publish.mkdir()
        for name in (data["instrumental"], data.get("vocals")):
            if name is None:
                continue
            raw = work / "raw" / name
            if not raw.is_file() or _reparse(raw) or raw.resolve().parent != (work / "raw").resolve():
                raise ValueError(f"Stem local ausente ou invalido: {name}")
            _emit(report, f"Validando e preparando {name}...")
            _ffmpeg(encoder, ["-protocol_whitelist", "file,pipe", "-xerror", "-i", str(raw),
                              "-map", "0:a:0", "-vn", "-sn", "-dn",
                              "-af", f"aresample={SAMPLE_RATE},apad=whole_len={frames},"
                              f"atrim=end_sample={frames},asetpts=N/SR/TB",
                              "-c:a", "pcm_s16le", "-ar", str(SAMPLE_RATE), "-ac", "2", str(publish / name)], **common)
            _wav_frames(publish / name, frames)
        if _signature(source) != original:
            raise RuntimeError("O arquivo de entrada mudou durante a separacao. Aguarde a copia terminar e tente novamente.")
        stem = re.sub(r'[^\w .-]', "_", source.stem, flags=re.UNICODE)[:48].strip(" .") or "Trilha"
        target = tracks / f"{stem}_{time.strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:12]}"
        publish.rename(target)
        instrumental = target / "Instrumental.wav"
        vocals = target / "Vocais.wav" if data.get("vocals") else None
        _emit(report, f"Separacao concluida! Instrumental salvo em {instrumental}")
        return instrumental, vocals


@contextlib.contextmanager
def _network_disabled():
    """Aplica-se somente ao worker isolado; nenhuma conexao Python e permitida."""
    def blocked(*args, **kwargs):
        raise RuntimeError("Rede desativada no separador offline; prepare o cache durante a instalacao.")
    targets = ((socket.socket, "connect"), (socket.socket, "connect_ex"),
               (socket, "create_connection"), (socket, "getaddrinfo"))
    saved = [(owner, name, getattr(owner, name)) for owner, name in targets]
    try:
        for owner, name in targets:
            setattr(owner, name, blocked)
        yield
    finally:
        for owner, name, original in saved:
            setattr(owner, name, original)


def _worker(root: Path, work: Path) -> None:
    root, work = root.resolve(strict=True), work.resolve(strict=True)
    if work.parent != (root / "Temp").resolve() or not work.name.startswith("stems_") or _reparse(work):
        raise ValueError("Workspace invalido para o worker de separacao.")
    cache = _cache(root)
    if metadata.version("audio-separator") != SEPARATOR_VERSION:
        raise RuntimeError(f"Instale o plugin isolado audio-separator[cpu]=={SEPARATOR_VERSION}.")
    source, output = work / "entrada.wav", work / "raw"
    _wav_frames(source)
    output.mkdir()
    with _network_disabled():
        import torch
        from audio_separator.separator import Separator

        class OfflineSeparator(Separator):
            def download_file_if_not_exists(self, url, output_path, verify_checksum=False):
                local = Path(output_path).resolve()
                if local.parent != cache.resolve() or not local.is_file():
                    raise FileNotFoundError(f"Arquivo ausente no cache offline: {local.name}")
                if verify_checksum and not self.verify_model_file_checksum(str(local)):
                    raise ValueError(f"Checksum invalido no modelo local: {local.name}")

            def download_file_from_first_available(self, urls, output_path):
                self.download_file_if_not_exists("", output_path, verify_checksum=True)

        torch.set_num_threads(min(4, max(1, os.cpu_count() or 1)))
        separator = OfflineSeparator(model_file_dir=str(cache), output_dir=str(output), output_format="WAV",
                                     use_soundfile=True, sample_rate=SAMPLE_RATE, chunk_duration=120,
                                     normalization_threshold=0.9, amplification_threshold=0.0,
                                     mdx_params={"hop_length": 1024, "segment_size": 256, "overlap": 0.25,
                                                 "batch_size": 1, "enable_denoise": False})
        separator.torch_device = separator.torch_device_cpu
        separator.onnx_execution_provider = ["CPUExecutionProvider"]
        separator.load_model(model_filename=MODEL_FILENAME)
        produced = separator.separate(str(source), custom_output_names={"Instrumental": "Instrumental", "Vocals": "Vocais"})
        produced_names = set()
        for name in produced:
            path = Path(name)
            path = path if path.is_absolute() else output / path
            if path.resolve(strict=True).parent != output.resolve() or _reparse(path):
                raise ValueError("O separador retornou um stem fora do workspace local.")
            produced_names.add(path.name)
        if "Instrumental.wav" not in produced_names:
            raise ValueError("O modelo nao retornou o stem instrumental esperado.")
        # Verifica finitude em blocos sem carregar a musica inteira novamente.
        import numpy as np
        import soundfile as sf
        for name in produced_names:
            if name not in {"Instrumental.wav", "Vocais.wav"}:
                raise ValueError(f"Nome inesperado no resultado local: {name}")
            count = 0
            for block in sf.blocks(str(output / name), blocksize=65536, dtype="float32", always_2d=True):
                if not np.isfinite(block).all():
                    raise ValueError(f"O modelo produziu amostras invalidas em {name}.")
                count += len(block)
            if not count:
                raise ValueError(f"O modelo produziu um stem vazio: {name}")
        result = {"instrumental": "Instrumental.wav", "vocals": "Vocais.wav" if "Vocais.wav" in produced_names else None}
        partial = work / "resultado.partial.json"
        partial.write_text(json.dumps(result), encoding="utf-8")
        partial.rename(work / "resultado.json")


def main() -> int:
    parser = argparse.ArgumentParser(description="Worker local de separacao do Reels Studio.")
    parser.add_argument("--worker", action="store_true", required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    args = parser.parse_args()
    try:
        _worker(args.root, args.work)
        return 0
    except Exception as exc:
        print(f"Falha no separador offline: {exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
