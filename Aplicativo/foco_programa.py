"""Qual programa estava na frente, para guardar cada vídeo na pasta do jogo. Só o nome do programa: nunca o título da janela."""
from __future__ import annotations

import ctypes
import re
import time
from collections import Counter, deque
from ctypes import wintypes
from pathlib import Path

import foco_gravar as motor

kernel32, version = ctypes.WinDLL("kernel32"), ctypes.WinDLL("version")
kernel32.OpenProcess.restype, kernel32.OpenProcess.argtypes = wintypes.HANDLE, [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
version.VerQueryValueW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.UINT)]
# Partes do próprio Windows: não são "o programa" que a pessoa estava usando.
SYSTEM = {"explorer", "searchapp", "searchhost", "shellexperiencehost", "startmenuexperiencehost", "lockapp", "applicationframehost",
          "textinputhost", "taskmgr", "dwm", "consent", "foco"}
RESERVED = {"con", "prn", "aux", "nul", *(f"{name}{number}" for name in ("com", "lpt") for number in range(10))}
_names: dict[str, str] = {}


def clean(text: str) -> str:
    """Nome que serve como pasta."""
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f™®©]', " ", text)
    text = re.sub(r"\s+", " ", text)[:40].strip(" .")
    return "" if text.casefold().split(".")[0] in RESERVED else text


def _description(path: str) -> str:
    size = version.GetFileVersionInfoSizeW(path, None)
    if not size:
        return ""
    data, found, length = ctypes.create_string_buffer(size), ctypes.c_void_p(), wintypes.UINT()
    if not version.GetFileVersionInfoW(path, 0, size, data) or not version.VerQueryValueW(
            data, r"\VarFileInfo\Translation", ctypes.byref(found), ctypes.byref(length)) or length.value < 4:
        return ""
    language, page = ctypes.cast(found, ctypes.POINTER(wintypes.WORD * 2)).contents
    if not version.VerQueryValueW(data, f"\\StringFileInfo\\{language:04x}{page:04x}\\FileDescription", ctypes.byref(found),
                                  ctypes.byref(length)) or not length.value:
        return ""
    return ctypes.wstring_at(found, length.value).rstrip("\0")


def name(hwnd: int | None) -> str:
    """O nome do programa dono desta janela, ou "" quando é o Windows ou o próprio Foco."""
    if not hwnd or motor.own_window(hwnd):
        return ""
    owner = wintypes.DWORD()
    motor.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
    process = kernel32.OpenProcess(0x1000, False, owner.value)
    if not process:
        return ""
    try:
        text, size = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
        if not kernel32.QueryFullProcessImageNameW(process, 0, text, ctypes.byref(size)):
            return ""
    finally:
        kernel32.CloseHandle(process)
    path = text.value
    if path not in _names:
        stem = Path(path).stem
        try:
            _names[path] = "" if stem.casefold() in SYSTEM else clean(_description(path)) or clean(stem)
        except OSError:
            _names[path] = clean(stem)
    return _names[path]


class Seen:
    """Anota o programa da frente a cada 2 segundos; a pasta é a do que ficou mais tempo."""

    def __init__(self):
        self.notes, self.last = deque(maxlen=7200), 0.0

    def look(self) -> None:
        now = time.monotonic()
        if now - self.last >= 2:
            self.last = now
            self.notes.append((now, name(motor.user32.GetForegroundWindow())))

    def most(self, seconds: float) -> str:
        since = time.monotonic() - seconds - 2
        found = Counter(text for moment, text in self.notes if moment >= since and text)
        return found.most_common(1)[0][0] if found else ""
