"""Ícone do Foco perto do relógio, para ele ficar escondido enquanto guarda os últimos minutos."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from pathlib import Path
from threading import Event, Thread

user32, shell32, kernel32 = ctypes.WinDLL("user32"), ctypes.WinDLL("shell32"), ctypes.WinDLL("kernel32")
Proc = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t)
user32.DefWindowProcW.argtypes, user32.DefWindowProcW.restype = [wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t], ctypes.c_ssize_t
user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, *[ctypes.c_int] * 4,
                                   wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p]
user32.CreateWindowExW.restype = wintypes.HWND
user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.UINT]
user32.LoadImageW.restype = wintypes.HANDLE
user32.CreatePopupMenu.restype = wintypes.HMENU
user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
user32.SetMenuDefaultItem.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.UINT]
user32.TrackPopupMenu.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, ctypes.c_void_p]
user32.DestroyMenu.argtypes, user32.DestroyIcon.argtypes = [wintypes.HMENU], [wintypes.HANDLE]
user32.DestroyWindow.argtypes = user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t]
kernel32.GetModuleHandleW.restype, kernel32.GetModuleHandleW.argtypes = wintypes.HMODULE, [wintypes.LPCWSTR]
CALL, CLOSE = 0x8001, 0x0010


class Class(ctypes.Structure):
    _fields_ = [("style", wintypes.UINT), ("proc", Proc), ("extra", ctypes.c_int), ("extra2", ctypes.c_int), ("instance", wintypes.HINSTANCE),
                ("icon", wintypes.HANDLE), ("cursor", wintypes.HANDLE), ("brush", wintypes.HANDLE), ("menu", wintypes.LPCWSTR), ("name", wintypes.LPCWSTR)]


class Data(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("window", wintypes.HWND), ("id", wintypes.UINT), ("flags", wintypes.UINT), ("message", wintypes.UINT),
                ("icon", wintypes.HANDLE), ("tip", wintypes.WCHAR * 128), ("state", wintypes.DWORD), ("mask", wintypes.DWORD),
                ("info", wintypes.WCHAR * 256), ("version", wintypes.UINT), ("title", wintypes.WCHAR * 64), ("info_flags", wintypes.DWORD),
                ("guid", ctypes.c_ubyte * 16), ("balloon", wintypes.HANDLE)]


shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(Data)]


class Tray(Thread):
    """``say(nome)`` é chamada em outra linha de execução, com o nome do item escolhido em ``items``."""

    def __init__(self, icon: Path, tip: str, items: list[tuple[str, str]], say):
        super().__init__(daemon=True)
        self.icon, self.tip, self.items, self.say = icon, tip, items, say
        self.window, self.shown, self.ready = None, False, Event()
        self.start()
        self.ready.wait(3)

    def run(self) -> None:
        try:
            self.proc = Proc(self.happened)
            instance, name = kernel32.GetModuleHandleW(None), f"FocoBandeja{id(self)}"
            kind = Class(proc=self.proc, instance=instance, name=name)
            user32.RegisterClassW(ctypes.byref(kind))
            self.again = user32.RegisterWindowMessageW("TaskbarCreated")  # a barra do Windows reiniciou
            self.window = user32.CreateWindowExW(0, name, "Foco", 0, 0, 0, 0, 0, None, None, instance, None)
            picture = user32.LoadImageW(None, str(self.icon), 1, user32.GetSystemMetrics(49), user32.GetSystemMetrics(50), 0x10)
            self.data = Data(size=ctypes.sizeof(Data), window=self.window, id=1, flags=7, message=CALL, icon=picture, tip=self.tip[:127])
            self.shown = bool(picture and shell32.Shell_NotifyIconW(0, ctypes.byref(self.data)))
        finally:
            self.ready.set()
        message = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            user32.DispatchMessageW(ctypes.byref(message))
        user32.DestroyIcon(picture)

    def happened(self, window, message, first, second):
        if message == CALL:
            if second & 0xFFFF == 0x0202:  # clique esquerdo
                self.say(self.items[0][0])
            elif second & 0xFFFF == 0x0205:
                self.menu(window)
            return 0
        if message == self.again:
            shell32.Shell_NotifyIconW(0, ctypes.byref(self.data))
            return 0
        if message == CLOSE:
            shell32.Shell_NotifyIconW(2, ctypes.byref(self.data))
            user32.DestroyWindow(window)
            return 0
        if message == 0x0002:
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(window, message, first, second)

    def menu(self, window) -> None:
        menu, point = user32.CreatePopupMenu(), wintypes.POINT()
        for number, (_name, text) in enumerate(self.items, 1):
            user32.AppendMenuW(menu, 0, number, text)
        user32.SetMenuDefaultItem(menu, 1, 0)
        user32.GetCursorPos(ctypes.byref(point))
        user32.SetForegroundWindow(window)  # sem isto o menu não some ao clicar fora
        chosen = user32.TrackPopupMenu(menu, 0x0100 | 0x0002, point.x, point.y, 0, window, None)
        user32.DestroyMenu(menu)
        if chosen:
            self.say(self.items[chosen - 1][0])

    def close(self) -> None:
        if self.window:
            user32.PostMessageW(self.window, CLOSE, 0, 0)
            self.join(2)
