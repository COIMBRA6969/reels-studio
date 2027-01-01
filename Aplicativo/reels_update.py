"""Aviso de versão nova e atualização pequena: baixa só o código do programa, confere e troca os arquivos.

Só lê a página pública do projeto no GitHub; nada do computador é enviado. Vídeos, fotos e ajustes não são tocados.
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import shutil
import tkinter as tk
import webbrowser
import zipfile
from pathlib import Path, PurePosixPath
from threading import Lock, Thread
from tkinter import messagebox
from urllib.request import Request, urlopen

from reels_versao import BASE, VERSION

PROJECT = "COIMBRA6969/reels-studio"
LATEST = f"https://api.github.com/repos/{PROJECT}/releases/latest"
FILES = f"https://github.com/{PROJECT}/releases/download/"
INSTALLER = f"https://github.com/{PROJECT}/releases/latest/download/Instalar-Reels-Studio.exe"
CODE = {".py", ".pyw", ".ps1", ".ico"}
EVERY = 6 * 3600 * 1000
LIMIT = 200 << 20
_lock = Lock()


class UpdateError(Exception):
    pass


def _open(address: str, timeout: int = 20):
    return urlopen(Request(address, headers={"User-Agent": "ReelsStudio", "Accept": "application/vnd.github+json" if "api." in address else "*/*"}),
                   timeout=timeout)


def number(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", text)[:4])


def look() -> dict | None:
    """A versão nova, ou None quando esta já é a mais nova. Sem internet dá OSError."""
    with _open(LATEST) as source:
        data = json.loads(source.read(2 << 20))
    version = str(data.get("tag_name", "")).lstrip("v")
    if not version or number(version) <= number(VERSION):
        return None
    for asset in data.get("assets", []):
        mark = str(asset.get("digest") or "")
        if asset.get("name") == f"Atualizacao-base{BASE}.zip" and mark.startswith("sha256:") and 0 < asset.get("size", 0) < LIMIT \
                and str(asset.get("browser_download_url", "")).startswith(FILES):
            return {"version": version, "link": asset["browser_download_url"], "mark": mark[7:], "size": asset["size"]}
    return {"version": version, "link": "", "mark": "", "size": 0}  # esta precisa do instalador inteiro


def _names(pack: zipfile.ZipFile) -> list[str]:
    names = [name for name in pack.namelist() if not name.endswith("/")]
    for name in names:
        parts = PurePosixPath(name).parts
        good = parts[0] == "Aplicativo" and "\\" not in name and ":" not in name and ".." not in parts and (
            len(parts) == 2 and PurePosixPath(name).suffix in CODE or len(parts) == 3 and parts[1] == "letras")
        if not good:
            raise UpdateError("O arquivo da atualização veio diferente do esperado. Nada foi trocado.")
    if not {"Aplicativo/reels_versao.py", "Aplicativo/reels_app.pyw", "Aplicativo/foco_app.pyw"} <= set(names):
        raise UpdateError("A atualização veio incompleta. Nada foi trocado.")
    if sum(item.file_size for item in pack.infolist()) > 2 * LIMIT:
        raise UpdateError("A atualização veio grande demais. Nada foi trocado.")
    return names


def install(root: Path, info: dict, report=lambda part: None) -> None:
    """Troca o código. Se algo falhar no meio, os arquivos antigos voltam."""
    root = Path(root)
    with _lock:
        work = root / "Temp" / "atualizacao"
        shutil.rmtree(work, ignore_errors=True)
        try:
            work.mkdir(parents=True)
            pack_path, digest, have = work / "nova.zip", hashlib.sha256(), 0
            with _open(info["link"], 30) as source, pack_path.open("wb") as out:
                while chunk := source.read(1 << 18):
                    have += len(chunk)
                    if have > info["size"]:
                        break
                    out.write(chunk)
                    digest.update(chunk)
                    report(have / info["size"])
            if have != info["size"] or digest.hexdigest() != info["mark"]:
                raise UpdateError("A atualização não baixou inteira. Tente de novo.")
            with zipfile.ZipFile(pack_path) as pack:
                names = _names(pack)
                pack.extractall(work / "nova")
            for name in names:
                if name.endswith((".py", ".pyw")):
                    ast.parse((work / "nova" / name).read_text(encoding="utf-8"))
            _swap(root, work, names)
        except UpdateError:
            raise
        except (OSError, SyntaxError, ValueError, zipfile.BadZipFile) as error:
            raise UpdateError("Não consegui atualizar. Confira a internet e tente de novo. O programa continua como estava.") from error
        finally:
            shutil.rmtree(work, ignore_errors=True)


def _swap(root: Path, work: Path, names: list[str]) -> None:
    app = root / "Aplicativo"
    old = [path for path in app.iterdir() if path.suffix in CODE and path.name != "reels_claude.py"]
    useless = [path for path in old if f"Aplicativo/{path.name}" not in names]  # código que a versão nova não usa mais
    done: list[tuple[Path, Path | None]] = []
    try:
        for name in [*names, *(f"Aplicativo/{path.name}" for path in useless)]:
            target, spare = root / name, None
            if target.exists():
                spare = work / "antiga" / name
                spare.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target, spare)
            done.append((target, spare))
            if name in names:
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(work / "nova" / name, target)
            else:
                target.unlink()
    except OSError:
        for target, spare in done:
            if spare is not None:
                shutil.copy2(spare, target)
            else:
                target.unlink(missing_ok=True)
        raise
    shutil.rmtree(app / "__pycache__", ignore_errors=True)


class Updates:
    """Procura sozinho ao abrir e a cada 6 horas. ``found(info)`` é chamada na janela quando há versão nova."""

    def __init__(self, window, root: Path, found, *, name: str):
        self.window, self.root, self.found, self.name = window, Path(root), found, name
        self.info, self.working, self.box, self.reopen = None, False, [], False
        window.after(4000, self.round)

    def round(self) -> None:
        self.search()
        self.window.after(EVERY, self.round)

    def search(self, told=None) -> None:
        """``told(texto)``: quando a pessoa pediu para procurar."""
        box: list = []

        def work() -> None:
            try:
                box.append((look(), ""))
            except (OSError, ValueError, KeyError, TypeError):
                box.append((None, "Não consegui procurar. Confira a internet."))

        def wait() -> None:
            if not box:
                self.window.after(200, wait)
                return
            info, problem = box[0]
            if told:
                told(problem or (f"Saiu a versão {info['version']}." if info else f"Você já tem a mais nova ({VERSION})."))
            if info and (self.info is None or self.info["version"] != info["version"]):
                self.info = info
                self.found(info)

        Thread(target=work, daemon=True).start()
        self.window.after(200, wait)

    def start(self, tell, done) -> None:
        """``tell(texto)`` mostra o andamento. ``done()`` fecha o programa para ele abrir de novo; ``None`` volta o botão."""
        info = self.info
        if info is None or self.working:
            return
        if not info["link"]:
            if messagebox.askyesno("Atualização", "Esta versão precisa do instalador completo (cerca de 1,3 GB).\n\nBaixar pelo navegador? "
                                   "Depois é só abrir o arquivo: não precisa desinstalar.", parent=self.window):
                webbrowser.open(INSTALLER)
            return
        if not messagebox.askyesno("Atualização", f"Atualizar para a versão {info['version']}? São {max(1, round(info['size'] / 1e6))} MB.\n\n"
                                   f"O {self.name} fecha e abre de novo sozinho. Seus vídeos, fotos e ajustes ficam.", parent=self.window):
            return
        self.working, state, ended = True, [0.0], []

        def work() -> None:
            try:
                install(self.root, info, lambda part: state.__setitem__(0, part))
                ended.append("")
            except UpdateError as error:
                ended.append(str(error))

        def wait() -> None:
            if not ended:
                tell(f"Baixando {state[0]:.0%}")
                self.window.after(150, wait)
                return
            self.working = False
            if ended[0]:
                tell("Atualizar")
                messagebox.showinfo("Atualização", ended[0], parent=self.window)
                return
            self.reopen = True
            tell("Pronto")
            done()

        Thread(target=work, daemon=True).start()
        wait()
