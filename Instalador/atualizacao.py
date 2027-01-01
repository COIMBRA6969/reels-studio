"""Monta a atualização pequena: só o código do programa. Uso: python atualizacao.py PASTA_DE_SAIDA

Se mudou algo em Ferramentas ou Modelos, aumente BASE em Aplicativo/reels_versao.py: quem tem a antiga vai receber o instalador inteiro.
"""
import os, re, sys, zipfile
from pathlib import Path

APP = Path(__file__).resolve().parent.parent / "Aplicativo"
sys.path.insert(0, str(APP))
sys.dont_write_bytecode = True
from reels_versao import BASE, VERSION

files = [path for path in sorted(APP.iterdir()) if path.suffix in {".py", ".pyw", ".ps1", ".ico"} and path.name != "reels_claude.py"]
files += [path for path in sorted((APP / "letras").iterdir()) if path.is_file()]
private = re.compile(rb"Users[\\/]+" + re.escape(os.environ["USERNAME"]).encode(), re.I)
for path in files:
    if private.search(path.read_bytes()):
        raise SystemExit(f"Dado pessoal dentro de: {path.name}")
target = Path(sys.argv[1]) / f"Atualizacao-base{BASE}.zip"
with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as pack:
    for path in files:
        pack.write(path, "Aplicativo/" + path.relative_to(APP).as_posix())
print(target, VERSION, f"{target.stat().st_size / 1e6:.1f} MB")
