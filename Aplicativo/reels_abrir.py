"""Abre o Reels Studio ou o Foco com o nome e o ícone certos no Gerenciador de Tarefas do Windows."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys


def start(name: str, app, *more, cwd=None) -> subprocess.Popen:
    """``name``: "Reels Studio" ou "Foco". São o mesmo Python, um com cada nome (``Instalador/nomear.py``)."""
    python = Path(sys.executable).with_name("pythonw.exe")  # o de sempre, se o outro faltar
    own = Path(getattr(sys, "_base_executable", sys.executable)).with_name(f"{name}.exe")
    env = dict(os.environ)
    if own.is_file():
        env["__PYVENV_LAUNCHER__"] = str(python)  # é assim que o Python acha as bibliotecas do app
        python = own
    return subprocess.Popen([str(python), str(app), *map(str, more)], cwd=cwd and str(cwd), env=env)
