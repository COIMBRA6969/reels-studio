"""Baixa sozinho a IA do roteiro, que não vai dentro do instalador para ele ficar pequeno.

O instalador roda este arquivo; se faltar internet na hora, "Criar roteiro" baixa no primeiro uso.
Vem da página oficial do modelo (Qwen, licença Apache 2.0), numa versão fixa, e só vale se a assinatura bater.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

PLACE = "https://huggingface.co/Qwen/Qwen3-VL-2B-Instruct-GGUF/resolve/52d6c8ffea26cc873ac5ad116f8631268d7eb503/"
FILES = (("mmproj-Qwen3VL-2B-Instruct-Q8_0.gguf", 445053216, "f9a68fabba69c3b81e153367b2c7521030b0fa8bb0de400c9599c8e6725f9c82"),
         ("Qwen3VL-2B-Instruct-Q4_K_M.gguf", 1107409952, "089d75c52f4b7ffc56ba998ffc50aae89fcafc755f9e7208aacca281dca6c2ae"))
TOTAL = sum(size for _name, size, _mark in FILES)


class DownloadError(RuntimeError):
    """Mensagem pronta para a pessoa ler."""


def folder(root: Path) -> Path:
    return Path(root) / "Modelos" / "roteiro"


def ready(root: Path) -> bool:
    return all((folder(root) / name).is_file() and (folder(root) / name).stat().st_size == size for name, size, _mark in FILES)


def _lock(path: Path):
    """Só um por vez: o instalador e o programa podem pedir juntos."""
    import msvcrt
    handle = open(path, "a+b")
    try:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        return handle
    except OSError:
        handle.close()
        return None


def download(root: Path, progress=lambda part: None, stop=lambda: False) -> None:
    """Baixa o que falta. ``progress`` recebe de 0 a 1. Continua de onde parou."""
    if ready(root):
        return
    place = folder(root)
    place.mkdir(parents=True, exist_ok=True)
    while (lock := _lock(place / "baixando.trava")) is None:
        if stop():
            raise DownloadError("Cancelado.")
        progress(sum(min(size, _have(place, name)) for name, size, _mark in FILES) / TOTAL)
        time.sleep(1)
    try:
        before = 0
        for name, size, mark in FILES:
            target = place / name
            if not (target.is_file() and target.stat().st_size == size):
                _file(place, name, size, mark, lambda done, before=before: progress((before + done) / TOTAL), stop)
            before += size
    finally:
        lock.close()
        (place / "baixando.trava").unlink(missing_ok=True)


def _have(place: Path, name: str) -> int:
    for path in (place / name, place / (name + ".parcial")):
        if path.is_file():
            return path.stat().st_size
    return 0


def _file(place: Path, name: str, size: int, mark: str, progress, stop) -> None:
    import shutil
    part, tries = place / (name + ".parcial"), 0
    while True:
        have = part.stat().st_size if part.is_file() else 0
        if have > size:
            part.unlink()
            have = 0
        if have < size:
            if shutil.disk_usage(place).free < size - have + (500 << 20):
                raise DownloadError("Falta espaço no disco para a IA do roteiro. Libere uns 2 GB e tente de novo.")
            try:
                headers = {"User-Agent": "Mozilla/5.0", **({"Range": f"bytes={have}-"} if have else {})}
                with urlopen(Request(PLACE + name, headers=headers), timeout=30) as source:
                    if have and source.status != 206:
                        have = 0  # o servidor mandou desde o começo
                    with open(part, "r+b" if have else "wb") as output:
                        output.seek(have)
                        while chunk := source.read(1 << 20):
                            if stop():
                                raise DownloadError("Cancelado.")
                            output.write(chunk)
                            have += len(chunk)
                            tries = 0
                            progress(have)
            except (URLError, OSError, ValueError) as error:
                if isinstance(error, HTTPError) and error.code == 416:
                    part.unlink(missing_ok=True)
                tries += 1
                if tries >= 5:
                    raise DownloadError("Não consegui baixar a IA do roteiro. Confira a internet e tente de novo: "
                                        "ela continua de onde parou.") from error
            if have < size:  # caiu no meio: espera um pouco e continua
                tries = max(tries, 1)
                for _ in range(2 * tries * 5):
                    if stop():
                        raise DownloadError("Cancelado.")
                    time.sleep(.1)
                continue
        digest = hashlib.sha256()
        with open(part, "rb") as source:
            while chunk := source.read(8 << 20):
                digest.update(chunk)
        if digest.hexdigest() != mark:
            part.unlink()
            raise DownloadError("A IA do roteiro chegou com defeito. Tente de novo.")
        os.replace(part, place / name)
        return


def ensure(root: Path, report=lambda text: None) -> None:
    """Para a tela: baixa se faltar, contando em porcentagem."""
    if ready(root):
        return
    last = [-1]

    def progress(part: float) -> None:
        if int(part * 100) != last[0]:
            last[0] = int(part * 100)
            report(f"Baixando a IA do roteiro: {last[0]}% de 1,5 GB. É só na primeira vez.")
    progress(0)
    download(root, progress)


if __name__ == "__main__":  # chamado pelo instalador
    last = -1

    def show(part: float) -> None:
        global last
        if int(part * 1000) != last:
            last = int(part * 1000)
            print(last, flush=True)
    try:
        download(Path(__file__).resolve().parent.parent, show)
    except (DownloadError, OSError) as problem:
        print(problem, file=sys.stderr)
        raise SystemExit(1)
