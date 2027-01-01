"""Abrir pelo Windows: botão direito em foto, vídeo ou .psd e dois cliques num .reels. Só para este usuário; o que já abre cada tipo não muda."""
from __future__ import annotations

from pathlib import Path

NAME = "ReelsStudio"
BASE = "Software\\Classes\\"


def register(root: Path) -> None:
    import winreg
    root = Path(root)
    python = root / "Ferramentas" / "venv" / "Scripts" / "pythonw.exe"
    command = f'"{python}" "{root / "Aplicativo" / "reels_app.pyw"}" --abrir "%1"'
    icon, wanted = str(root / "Aplicativo" / "reels_studio.ico"), []
    for kind in (".psd", "image", "video"):
        key = f"SystemFileAssociations\\{kind}\\shell\\{NAME}"
        wanted += [(key, "", "Abrir com Reels Studio"), (key, "Icon", icon), (f"{key}\\command", "", command)]
    wanted += [(".reels", "", f"{NAME}.Video"), (f"{NAME}.Video", "", "Vídeo editável do Reels Studio"),
               (f"{NAME}.Video\\DefaultIcon", "", icon), (f"{NAME}.Video\\shell\\open\\command", "", command)]
    for key, name, value in wanted:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, BASE + key, 0, winreg.KEY_READ | winreg.KEY_WRITE) as opened:
            try:
                if winreg.QueryValueEx(opened, name)[0] == value:
                    continue
            except OSError:
                pass
            winreg.SetValueEx(opened, name, 0, winreg.REG_SZ, value)
