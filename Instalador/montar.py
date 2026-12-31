"""Monta "Instalar Reels Studio.exe" num arquivo só.

Uso: D:\\Reels\\Ferramentas\\venv\\Scripts\\python.exe montar.py DESTINO.exe [--completo]
Só entra o que está na lista abaixo: nenhum vídeo, foto, preferência ou histórico de quem monta.
"""
import hashlib, lzma, os, re, struct, subprocess, sys, time, zlib
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HERE = Path(__file__).resolve().parent
TOOLS = ROOT / "Ferramentas"
PYTHON = "Ferramentas/python/cpython-3.11"
BASE = TOOLS / "python" / "cpython-3.11.18-windows-x86_64-none"
CSC = r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
VENVS = ["venv", "plugins/audio", "plugins/beat", "plugins/scenes", "plugins/subject"]
# Bibliotecas da Microsoft que podem faltar num computador novo (redistribuição permitida).
RUNTIME = ["msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll", "msvcp140_atomic_wait.dll", "msvcp140_codecvt_ids.dll",
           "vcruntime140.dll", "vcruntime140_1.dll", "vcruntime140_threads.dll", "concrt140.dll", "vcomp140.dll"]
BLOCK = 32 * 1024 * 1024  # os arquivos entram emendados e comprimidos em blocos deste tamanho
SKIP = re.compile(r"(^|/)(__pycache__|\.temp|include|libs)(/|$)|\.(whl|lib|pdb|pyc)$|\.exe\.(original|novo)$|/direct_url\.json$|/Lib/test/"
                  r"|/site-packages/(numpy|scipy|numba|llvmlite|sympy|networkx|matplotlib|librosa|sklearn|pandas)/(.*/)?tests?/", re.I)


def compile_exe(name, *, out=None, icon="reels_studio_escuro.ico", define=""):
    out = out or HERE / f"{name}.exe"
    subprocess.run([CSC, "/nologo", "/target:winexe", "/platform:x64", "/optimize+", "/codepage:65001",
                    f"/win32icon:{ROOT / 'Aplicativo' / icon}", *([f"/define:{define}"] if define else []), "/r:Microsoft.CSharp.dll", "/r:System.Core.dll",
                    "/r:System.Drawing.dll", "/r:System.Windows.Forms.dll", f"/out:{out}", str(HERE / f"{name}.cs")], check=True)
    return out


def contents():
    """Pares (arquivo daqui, caminho lá)."""
    files = {}

    def tree(folder, place, keep=lambda name: True):
        for base, folders, names in os.walk(folder):
            relative = Path(base).relative_to(folder).as_posix()
            folders[:] = [name for name in folders if name != "__pycache__"]
            for name in names:
                there = "/".join(part for part in (place, "" if relative == "." else relative, name) if part)
                if not SKIP.search(there) and keep(there):
                    files[there] = Path(base) / name

    app = ROOT / "Aplicativo"
    for path in app.iterdir():
        if path.suffix in {".py", ".pyw", ".ps1", ".ico"} and path.name != "reels_claude.py":
            files[f"Aplicativo/{path.name}"] = path
    tree(app / "letras", "Aplicativo/letras")
    # A IA do roteiro (1,5 GB) fica de fora: o instalador baixa sozinho com reels_baixar.py. "--completo" põe dentro.
    tree(ROOT / "Modelos", "Modelos", lambda there: "--completo" in sys.argv or not there.startswith("Modelos/roteiro/"))
    tree(TOOLS / "ffmpeg", "Ferramentas/ffmpeg")
    tree(BASE, PYTHON)
    for venv in VENVS:
        tree(TOOLS / venv, f"Ferramentas/{venv}", lambda there: "/Scripts/" not in there and not there.endswith("/pyvenv.cfg"))
        for name in ("python.exe", "pythonw.exe"):  # o original lê pyvenv.cfg; o do uv tem a pasta deste PC gravada
            files[f"Ferramentas/{venv}/Scripts/{name}"] = BASE / "Lib" / "venv" / "scripts" / "nt" / name
    tree(TOOLS / "plugins/roteiro", "Ferramentas/plugins/roteiro", lambda there: not re.search(r"yt-dlp_\d", there))
    tree(TOOLS / "plugins/denoise", "Ferramentas/plugins/denoise")
    system = Path(os.environ["SystemRoot"]) / "System32"
    for name in RUNTIME:
        for place in (PYTHON, "Ferramentas/plugins/roteiro"):
            files[f"{place}/{name}"] = system / name
    files["Reels Studio.exe"] = compile_exe("Iniciador")
    files["Foco.exe"] = compile_exe("Iniciador", out=HERE / "Foco.exe", icon="foco_escuro.ico", define="FOCO")
    for needed in ("Aplicativo/foco_app.pyw", "Aplicativo/foco_gravar.py", "Aplicativo/foco_desenho.py", "Aplicativo/foco_escuro.ico",
                   "Aplicativo/foco_claro.ico", "Aplicativo/reels_baixar.py", "Modelos/voz/vector_estimator.onnx", "Modelos/figurinhas/figurinhas.zip",
                   "Modelos/letras/amostras.zip", "Aplicativo/letras/Anton-400.ttf", "Aplicativo/reels_ler_texto.ps1", f"{PYTHON}/Reels Studio.exe", f"{PYTHON}/Foco.exe",
                   "Modelos/foto/BiRefNet_lite.onnx", "Modelos/foto/realesr-general-x4v3.onnx"):
        if needed not in files:
            raise SystemExit(f"Falta {needed}")
    files["LEIA-ME.txt"] = HERE / "LEIA-ME.txt"
    files["Licencas.txt"] = HERE / "Licencas.txt"
    return files


def main():
    target = Path(sys.argv[1]).resolve()
    start = time.time()
    import nomear
    nomear.apply()  # nome e ícone no Gerenciador de Tarefas
    installer = compile_exe("Instalador")
    files = contents()
    private = re.compile(re.escape(os.environ["USERNAME"]).encode() + rb"[\\/@]|Users[\\/]+" + re.escape(os.environ["USERNAME"]).encode(), re.I)
    plain = os.environ["USERNAME"].lower().encode()  # a busca simples é muito mais rápida; a completa só confirma
    unique, order, suspects = {}, [], []

    def inspect(pair):
        there, path = pair
        digest, tail = hashlib.sha256(), b""
        found = False
        room = min(BLOCK, path.stat().st_size + 1)  # pedir 32 MB por arquivo pequeno deixava a montagem 10 vezes mais lenta
        with open(path, "rb") as source:
            while chunk := source.read(room):
                digest.update(chunk)
                found = found or plain in (tail + chunk).lower() and bool(private.search(tail + chunk))
                tail = chunk[-64:]
        return there, path, path.stat().st_size, digest.hexdigest(), found

    with ThreadPoolExecutor(8) as pool:
        for there, path, size, digest, found in pool.map(inspect, sorted(files.items())):
            if found:
                suspects.append(there)
            if digest not in unique:
                unique[digest] = (path, size, [])
                order.append(digest)
            unique[digest][2].append(there)
    if suspects:
        raise SystemExit("Dado pessoal dentro de: " + ", ".join(suspects[:20]))
    total = sum(item[1] for item in unique.values())
    print(f"{len(files)} arquivos, {len(unique)} diferentes, {total / 2**30:.2f} GB, {time.time() - start:.0f}s", flush=True)

    # Parecidos lado a lado comprimem mais: por tipo, depois por nome.
    order.sort(key=lambda digest: (unique[digest][0].suffix.lower(), unique[digest][0].name.lower(), digest))
    way = [{"id": lzma.FILTER_LZMA1, "dict_size": BLOCK, "lc": 3, "lp": 0, "pb": 2, "mode": lzma.MODE_NORMAL, "nice_len": 128,
            "mf": lzma.MF_BT4, "depth": 0}]

    def pack(chunk):
        # Modelo de IA quase não encolhe: uma amostra diz se vale gastar tempo nele.
        if len(zlib.compress(chunk[len(chunk) // 2:][:1 << 20], 1)) > .97 * min(1 << 20, len(chunk) - len(chunk) // 2):
            return chunk, len(chunk)
        small = lzma.compress(chunk, format=lzma.FORMAT_RAW, filters=way)
        return (small, len(chunk)) if len(small) < len(chunk) * 0.98 else (chunk, len(chunk))

    def chunks():
        waiting = bytearray()
        for digest in order:
            check = hashlib.sha256()
            with open(unique[digest][0], "rb") as source:
                while piece := source.read(min(BLOCK - len(waiting), unique[digest][1] + 1)):
                    check.update(piece)
                    waiting += piece
                    if len(waiting) == BLOCK:
                        yield bytes(waiting)
                        waiting.clear()
            if check.hexdigest() != digest:
                raise SystemExit(f"{unique[digest][0]} mudou durante a montagem. Monte de novo.")
        if waiting:
            yield bytes(waiting)

    partial, blocks, coming = target.with_suffix(".parcial"), [], chunks()
    with open(partial, "wb") as out, ThreadPoolExecutor(5) as pool:
        out.write(installer.read_bytes())
        begin, waiting = out.tell(), deque()
        while True:
            while len(waiting) < 7 and (chunk := next(coming, None)) is not None:
                waiting.append(pool.submit(pack, chunk))
            if not waiting:
                break
            small, real = waiting.popleft().result()
            out.write(small)
            blocks.append(f"{len(small)}:{real}")
        lines = [f"{begin}\t{','.join(blocks)}"]
        lines += ["\t".join([str(unique[digest][1]), digest, *(place.replace("/", "\\") for place in unique[digest][2])]) for digest in order]
        engine = zlib.compressobj(9, zlib.DEFLATED, -15)
        index = engine.compress("\n".join(lines).encode("utf-8")) + engine.flush()
        position = out.tell()
        out.write(index)
        out.write(struct.pack("<8sqii", b"REELSPK2", position, len(index), 0))
    os.replace(partial, target)
    print(f"{target} {target.stat().st_size / 2**30:.2f} GB, {time.time() - start:.0f}s")


if __name__ == "__main__":
    main()
