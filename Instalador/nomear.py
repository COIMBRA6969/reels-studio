"""Põe o nome e o ícone do Reels Studio e do Foco no Python que vem com o programa, para o Gerenciador de Tarefas mostrar certo.

Uso: python nomear.py  (refaz só o que ainda não foi feito; o arquivo original fica ao lado, terminado em .original)
Cria também "Reels Studio.exe" e "Foco.exe" na pasta do Python: são o mesmo Python, cada um com o seu nome.
"""
import ctypes, os, shutil, struct
from ctypes import wintypes as W
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS, APP = ROOT / "Ferramentas", ROOT / "Aplicativo"
BASE = TOOLS / "python" / "cpython-3.11.18-windows-x86_64-none"
ICON, GROUP, VERSION = 3, 14, 16
api = ctypes.WinDLL("kernel32", use_last_error=True)
api.LoadLibraryExW.restype = api.BeginUpdateResourceW.restype = W.HANDLE
api.LoadLibraryExW.argtypes = W.LPCWSTR, W.HANDLE, W.DWORD
api.FreeLibrary.argtypes = (W.HANDLE,)
api.BeginUpdateResourceW.argtypes = W.LPCWSTR, W.BOOL
api.UpdateResourceW.argtypes = W.HANDLE, ctypes.c_void_p, ctypes.c_void_p, W.WORD, ctypes.c_char_p, W.DWORD
api.EndUpdateResourceW.argtypes = W.HANDLE, W.BOOL
NAMES = ctypes.WINFUNCTYPE(W.BOOL, W.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
LANGS = ctypes.WINFUNCTYPE(W.BOOL, W.HANDLE, ctypes.c_void_p, ctypes.c_void_p, W.WORD, ctypes.c_void_p)
api.EnumResourceNamesW.argtypes = W.HANDLE, ctypes.c_void_p, NAMES, ctypes.c_void_p
api.EnumResourceLanguagesW.argtypes = W.HANDLE, ctypes.c_void_p, ctypes.c_void_p, LANGS, ctypes.c_void_p


def old_ones(path):
    """(tipo, nome, idioma) do ícone e da ficha que o arquivo já tem; o resto não se mexe."""
    found, library = [], api.LoadLibraryExW(str(path), None, 2)
    if not library:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        for kind in (ICON, GROUP, VERSION):
            def each(_module, _kind, name, _more, kind=kind):
                key = name if name < 65536 else ctypes.wstring_at(name)
                api.EnumResourceLanguagesW(library, kind, name, LANGS(lambda *item: found.append((kind, key, item[3])) or True), None)
                return True
            api.EnumResourceNamesW(library, kind, NAMES(each), None)
    finally:
        api.FreeLibrary(library)
    return found


def sheet(title, file):
    """A ficha do arquivo (nome, produto, versão) no formato do Windows."""
    def node(key, value=b"", kind=1, children=b"", units=None):
        body = key.encode("utf-16-le") + b"\0\0"
        body += b"\0" * (-(len(body) + 6) % 4) + value
        if children:
            body += b"\0" * (-(len(body) + 6) % 4) + children
        return struct.pack("<HHH", len(body) + 6, len(value) if units is None else units, kind) + body

    def joined(items):
        made = b""
        for item in items:
            made += b"\0" * (-len(made) % 4) + item
        return made

    texts = {"CompanyName": "Reels Studio", "FileDescription": title, "FileVersion": "1.0", "InternalName": title, "OriginalFilename": file,
             "ProductName": "Reels Studio", "ProductVersion": "1.0", "Comments": "Feito com Python (python.org), licença PSF"}
    strings = joined(node(key, (text + "\0").encode("utf-16-le"), units=len(text) + 1) for key, text in texts.items())
    fixed = struct.pack("<13I", 0xFEEF04BD, 0x10000, 0x10000, 0, 0x10000, 0, 0x3F, 0, 0x40004, 1, 0, 0, 0)
    return node("VS_VERSION_INFO", fixed, 0, joined((node("StringFileInfo", children=node("041604B0", children=strings)),
                                                     node("VarFileInfo", children=node("Translation", struct.pack("<HH", 0x416, 0x4B0), 0)))))


def brand(path, title, icon, file):
    data = icon.read_bytes()
    count = struct.unpack_from("<H", data, 4)[0]
    entries = [struct.unpack_from("<BBBBHHII", data, 6 + 16 * index) for index in range(count)]
    group = struct.pack("<HHH", 0, 1, count) + b"".join(struct.pack("<BBBBHHIH", *entry[:7], index + 1) for index, entry in enumerate(entries))
    old, handle = old_ones(path), api.BeginUpdateResourceW(str(path), False)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    changes = [(kind, name, lang, None) for kind, name, lang in old]
    changes += [(ICON, index + 1, 0x416, data[entry[7]:entry[7] + entry[6]]) for index, entry in enumerate(entries)]
    changes += [(GROUP, 1, 0x416, group), (VERSION, 1, 0x416, sheet(title, file))]
    for kind, name, lang, value in changes:
        text = ctypes.create_unicode_buffer(name) if isinstance(name, str) else None
        if not api.UpdateResourceW(handle, kind, ctypes.cast(text, ctypes.c_void_p) if text else name, lang, value, len(value or b"")):
            error = ctypes.WinError(ctypes.get_last_error())
            api.EndUpdateResourceW(handle, True)
            raise error
    if not api.EndUpdateResourceW(handle, False):
        raise ctypes.WinError(ctypes.get_last_error())


def put(source, target, title, icon):
    """Troca de uma vez; se o programa está aberto, o arquivo antigo só muda de nome."""
    if target.is_file() and title.encode("utf-16-le") in target.read_bytes():
        return False
    made = target.with_name(target.name + ".novo")
    shutil.copyfile(source, made)
    brand(made, title, icon, target.name)
    if target.is_file():
        os.replace(target, target.with_name(target.name + ".original"))
    os.rename(made, target)
    return True


def apply():
    reels, foco = APP / "reels_studio_escuro.ico", APP / "foco_escuro.ico"
    plain = next(path for path in (BASE / "pythonw.exe.original", BASE / "pythonw.exe") if path.is_file())
    made = [name for name, title, icon in (("Reels Studio.exe", "Reels Studio", reels), ("Foco.exe", "Foco - Gravar tela", foco))
            if put(plain, BASE / name, title, icon)]
    places = [BASE, BASE / "Lib" / "venv" / "scripts" / "nt", TOOLS / "venv" / "Scripts", *(TOOLS / "plugins").glob("*/Scripts")]
    for place in places:
        for name in ("python.exe", "pythonw.exe"):
            if (place / name).is_file() and put(place / name, place / name, "Reels Studio", reels):
                made.append(str((place / name).relative_to(TOOLS)))
    return made


if __name__ == "__main__":
    print(apply())
