"""Soltar no app o que vem do navegador, além de arquivos: a foto em si, o endereço dela ou o link da página.

O Windows entrega isso por OLE (IDropTarget). ``install`` devolve False quando não dá; aí vale o reels_drop, só com arquivos.
Aqui nada é baixado nem aberto: quem recebe decide.
"""
from __future__ import annotations

import base64
import ctypes
from ctypes import POINTER, byref, c_int32, c_int64, c_size_t, c_uint32, c_void_p, wintypes
import html
import re
import sys

MOST_BYTES = 64 << 20
MOST_FILES = 500
COPY = 1
HDROP = 15
GLOBAL, STREAM = 1, 4

ole32, kernel32, user32, shell32 = (ctypes.WinDLL(name) for name in ("ole32", "kernel32", "user32", "shell32"))
kernel32.GlobalLock.argtypes, kernel32.GlobalLock.restype = [c_void_p], c_void_p
kernel32.GlobalUnlock.argtypes = [c_void_p]
kernel32.GlobalSize.argtypes, kernel32.GlobalSize.restype = [c_void_p], c_size_t
ole32.RegisterDragDrop.argtypes, ole32.RevokeDragDrop.argtypes = [c_void_p, c_void_p], [c_void_p]
ole32.OleInitialize.argtypes = ole32.ReleaseStgMedium.argtypes = [c_void_p]
user32.RegisterClipboardFormatW.argtypes, user32.RegisterClipboardFormatW.restype = [wintypes.LPCWSTR], c_uint32
user32.GetAncestor.argtypes, user32.GetAncestor.restype = [c_void_p, c_uint32], c_void_p
shell32.DragQueryFileW.argtypes = [c_void_p, c_uint32, wintypes.LPWSTR, c_uint32]


class Format(ctypes.Structure):
    _fields_ = [("kind", ctypes.c_ushort), ("device", c_void_p), ("aspect", c_uint32), ("index", ctypes.c_long), ("medium", c_uint32)]


class Medium(ctypes.Structure):
    _fields_ = [("kind", c_uint32), ("data", c_void_p), ("owner", c_void_p)]


def _format(kind: int, index: int = -1, medium: int = GLOBAL) -> Format:
    return Format(kind, None, 1, index, medium)


def _method(pointer: int, number: int, *types):
    table = ctypes.cast(c_void_p(pointer), POINTER(POINTER(c_void_p)))[0]
    return ctypes.WINFUNCTYPE(c_int32, c_void_p, *types)(table[number])


def _memory(handle) -> bytes:
    size = min(kernel32.GlobalSize(handle), MOST_BYTES)
    place = kernel32.GlobalLock(handle)
    try:
        return ctypes.string_at(place, size) if place else b""
    finally:
        kernel32.GlobalUnlock(handle)


def _stream(pointer: int) -> bytes:
    try:
        _method(pointer, 5, c_int64, c_uint32, c_void_p)(pointer, 0, 0, None)  # volta ao começo
    except OSError:
        pass
    read, parts, total = _method(pointer, 3, c_void_p, c_uint32, c_void_p), [], 0
    buffer, got = ctypes.create_string_buffer(1 << 20), c_uint32()
    while total < MOST_BYTES and read(pointer, buffer, len(buffer), byref(got)) >= 0 and got.value:
        parts.append(buffer.raw[:got.value])
        total += got.value
    return b"".join(parts)


def _read(source: int, wanted: Format, use=None) -> bytes | list | None:
    medium = Medium()
    if _method(source, 3, c_void_p, c_void_p)(source, byref(wanted), byref(medium)) < 0:
        return None
    try:
        if use is not None:
            return use(medium.data)
        return _memory(medium.data) if medium.kind == GLOBAL else _stream(medium.data) if medium.kind == STREAM and medium.data else None
    finally:
        ole32.ReleaseStgMedium(byref(medium))


def _names(handle) -> list[str]:
    found = []
    for index in range(min(shell32.DragQueryFileW(handle, 0xFFFFFFFF, None, 0), MOST_FILES)):
        buffer = ctypes.create_unicode_buffer(shell32.DragQueryFileW(handle, index, None, 0) + 1)
        shell32.DragQueryFileW(handle, index, buffer, len(buffer))
        found.append(buffer.value)
    return [name for name in found if name]


def _kind(name: str) -> int:
    return user32.RegisterClipboardFormatW(name)


def contents(source: int) -> dict:
    """{"arquivos": [caminhos], "dados": [(nome, bytes)], "links": [endereços]}, só com o que veio."""
    paths = _read(source, _format(HDROP), _names)
    if paths:
        return {"arquivos": paths, "dados": [], "links": []}
    data, links = [], []
    group = _read(source, _format(_kind("FileGroupDescriptorW")))
    if group and len(group) >= 4:
        for index in range(min(int.from_bytes(group[:4], "little"), MOST_FILES)):
            entry = group[4 + 592 * index:4 + 592 * (index + 1)]
            if len(entry) < 592:
                break
            body = _read(source, _format(_kind("FileContents"), index, GLOBAL | STREAM))
            if body:
                data.append((entry[72:].decode("utf-16-le", "replace").split("\0")[0], body))
    page = _read(source, _format(_kind("HTML Format")))
    if page:
        text = page.decode("utf-8", "replace")
        text = text.partition("<!--StartFragment-->")[2] or text
        found = re.search(r"<img\b[^>]*?\ssrc\s*=\s*(?:\"([^\"]+)\"|'([^']+)')", text, re.I)
        if found:
            address = html.unescape(found[1] or found[2])
            inside = re.match(r"data:image/([a-z]+)[^,]*;base64,(.+)", address, re.I | re.S)
            if inside:
                try:
                    data.append((f"Foto.{inside[1].lower()}", base64.b64decode(inside[2])))
                except ValueError:
                    pass
            elif address.startswith("//"):
                links.append("https:" + address)
            elif re.match(r"https?://", address, re.I):
                links.append(address)
    for name, code in (("UniformResourceLocatorW", "utf-16-le"), (None, "utf-16-le")):
        text = _read(source, _format(_kind(name) if name else 13))
        address = text.decode(code, "replace").split("\0")[0].strip() if text else ""
        if re.match(r"https?://\S+$", address, re.I) and address not in links:
            links.append(address)
    return {"arquivos": [], "dados": data, "links": links}


_HRESULT = c_int32
_SIGNS = [ctypes.WINFUNCTYPE(_HRESULT, c_void_p, c_void_p, c_void_p), ctypes.WINFUNCTYPE(c_uint32, c_void_p), ctypes.WINFUNCTYPE(c_uint32, c_void_p),
          ctypes.WINFUNCTYPE(_HRESULT, c_void_p, c_void_p, c_uint32, c_int64, POINTER(c_uint32)),
          ctypes.WINFUNCTYPE(_HRESULT, c_void_p, c_uint32, c_int64, POINTER(c_uint32)), ctypes.WINFUNCTYPE(_HRESULT, c_void_p),
          ctypes.WINFUNCTYPE(_HRESULT, c_void_p, c_void_p, c_uint32, c_int64, POINTER(c_uint32))]
_MINE = (bytes.fromhex("0000000000000000c000000000000046"), bytes.fromhex("2201000000000000c000000000000046"))  # IUnknown e IDropTarget
_kept: list = []  # o Windows guarda o endereço destas peças: nunca podem sumir com o programa aberto


class Target:
    def __init__(self, window, callback):
        self.window, self.callback, self.alive = window, callback, True
        self.calls = [sign(self.safe(call)) for sign, call in zip(_SIGNS, (self.query, lambda _me: 2, lambda _me: 1, self.enter, self.over,
                                                                             lambda _me: 0, self.drop))]
        self.table = (c_void_p * 7)(*(ctypes.cast(call, c_void_p) for call in self.calls))
        self.me = c_void_p(ctypes.addressof(self.table))
        self.address = ctypes.addressof(self.me)

    @staticmethod
    def safe(call):
        def run(*args):
            try:
                return call(*args)
            except BaseException:  # um erro nunca pode subir para dentro do Windows
                return -2147467259
        return run

    def query(self, _me, wanted, out) -> int:
        good = ctypes.string_at(wanted, 16) in _MINE
        ctypes.cast(out, POINTER(c_void_p))[0] = self.address if good else None
        return 0 if good else -2147467262

    def enter(self, _me, _source, _keys, _spot, effect) -> int:
        effect[0] &= COPY
        return 0

    def over(self, _me, _keys, _spot, effect) -> int:
        effect[0] &= COPY
        return 0

    def drop(self, _me, source, _keys, _spot, effect) -> int:
        effect[0] &= COPY
        found = contents(source)
        if self.alive and any(found.values()):
            self.window.after(1, lambda: self.callback(found))
        return 0


def install(window, callback) -> bool:
    """``callback`` recebe o resultado de ``contents``, na thread da janela."""
    if sys.platform != "win32" or ctypes.sizeof(c_void_p) != 8:
        return False
    try:
        window.update_idletasks()
        if ole32.OleInitialize(None) < 0:
            return False
        handle = user32.GetAncestor(window.winfo_id(), 2) or window.winfo_id()
        target = Target(window, callback)
        _kept.append(target)
        if ole32.RegisterDragDrop(handle, target.address) != 0:
            return False

        def gone(event) -> None:
            if event.widget is window and target.alive:
                target.alive = False
                ole32.RevokeDragDrop(handle)

        window.bind("<Destroy>", gone, add="+")
        return True
    except (OSError, AttributeError):
        return False
