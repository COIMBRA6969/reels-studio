"""Windows file drops for Tk, without external packages.

Call ``install_drop(root, callback)`` from the Tk UI thread after creating the
root. The callback receives a list of Unicode paths through ``after_idle``.
The function returns False when native drops cannot be installed; the GUI can
keep its normal file-picker button. No paths are opened or executed here.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import logging
import os
import sys
import threading
from typing import Any, Callable
import weakref


WM_DROPFILES = 0x0233
WM_NCDESTROY = 0x0082
GA_ROOT = 2
MAX_DROP_FILES = 10000
MAX_PATH_CHARACTERS = 32767
LOG = logging.getLogger(__name__)

_API: _WindowsAPI | None = None
_API_LOCK = threading.Lock()
_HOOKS: dict[tuple[int, int], _DropHook] = {}
_WINDOW_ATTRIBUTE = "_reels_native_drop_hook"


def _log_exception(message: str) -> None:
    # Logging must never allow an exception to escape a native WNDPROC.
    try:
        LOG.debug(message, exc_info=True)
    except BaseException:
        pass


def _dispatch_native(hwnd, message, wparam, lparam, subclass_id, reference):
    """One process-lifetime callback: never free a thunk while it is running."""
    api = _API
    if api is None:
        return 0
    try:
        hook = _HOOKS.get((int(hwnd or 0), int(subclass_id)))
        if hook is not None:
            return hook.on_message(int(message), wparam, lparam)
    except BaseException:
        _log_exception("Unexpected exception in the native file-drop procedure.")
        if message == WM_DROPFILES:
            # on_drop owns DragFinish in a finally block. Do not free it twice.
            return 0
    try:
        return api.def_subclass_proc(hwnd, message, wparam, lparam)
    except BaseException:
        _log_exception("Could not forward a native window message.")
        return 0


class _WindowsAPI:
    def __init__(self):
        shell = ctypes.WinDLL("shell32.dll", use_last_error=True)
        common = ctypes.WinDLL("comctl32.dll", use_last_error=True)
        user = ctypes.WinDLL("user32.dll", use_last_error=True)
        kernel = ctypes.WinDLL("kernel32.dll", use_last_error=True)
        # Explicit pointer-sized types are required for both 32-bit and 64-bit
        # Python. ctypes' default int restype would truncate LRESULT/HWND.
        uint_ptr, long_ptr = ctypes.c_size_t, ctypes.c_ssize_t
        proc_type = ctypes.WINFUNCTYPE(
            long_ptr, wintypes.HWND, wintypes.UINT, uint_ptr, long_ptr,
            uint_ptr, uint_ptr,
        )
        self.set_subclass = common.SetWindowSubclass
        self.set_subclass.argtypes = [wintypes.HWND, proc_type, uint_ptr, uint_ptr]
        self.set_subclass.restype = wintypes.BOOL
        self.remove_subclass = common.RemoveWindowSubclass
        self.remove_subclass.argtypes = [wintypes.HWND, proc_type, uint_ptr]
        self.remove_subclass.restype = wintypes.BOOL
        self.def_subclass_proc = common.DefSubclassProc
        self.def_subclass_proc.argtypes = [wintypes.HWND, wintypes.UINT, uint_ptr, long_ptr]
        self.def_subclass_proc.restype = long_ptr
        self.accept_files = shell.DragAcceptFiles
        self.accept_files.argtypes = [wintypes.HWND, wintypes.BOOL]
        self.accept_files.restype = None
        self.query_file = shell.DragQueryFileW
        self.query_file.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
        self.query_file.restype = wintypes.UINT
        self.finish_drop = shell.DragFinish
        self.finish_drop.argtypes = [wintypes.HANDLE]
        self.finish_drop.restype = None
        self.is_window = user.IsWindow
        self.is_window.argtypes = [wintypes.HWND]
        self.is_window.restype = wintypes.BOOL
        self.get_ancestor = user.GetAncestor
        self.get_ancestor.argtypes = [wintypes.HWND, wintypes.UINT]
        self.get_ancestor.restype = wintypes.HWND
        self.window_thread = user.GetWindowThreadProcessId
        self.window_thread.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        self.window_thread.restype = wintypes.DWORD
        self.current_thread = kernel.GetCurrentThreadId
        self.current_thread.argtypes = []
        self.current_thread.restype = wintypes.DWORD
        self.current_process = kernel.GetCurrentProcessId
        self.current_process.argtypes = []
        self.current_process.restype = wintypes.DWORD
        # Kept by the module's _API for the process lifetime, including after
        # every root is destroyed. Hook records themselves are released.
        self.native_proc = proc_type(_dispatch_native)


def _get_api() -> _WindowsAPI:
    global _API
    with _API_LOCK:
        if _API is None:
            _API = _WindowsAPI()
        return _API


class _DropHook:
    def __init__(self, window: Any, hwnd: int, api: _WindowsAPI,
                 callback: Callable[[list[str]], object]):
        self.window = weakref.ref(window)
        self.hwnd = hwnd
        self.api = api
        self.callback = callback
        self.subclass_id = id(self)
        self.bind_id: str | None = None
        self.pending: set[str] = set()
        self.closed = False
        self.installed = False

    def on_message(self, message: int, wparam, lparam):
        if message == WM_DROPFILES:
            self.on_drop(wparam)
            return 0
        if message == WM_NCDESTROY:
            self.close(native_destroy=True)
        return self.api.def_subclass_proc(self.hwnd, message, wparam, lparam)

    def on_drop(self, handle) -> None:
        try:
            count = int(self.api.query_file(handle, 0xFFFFFFFF, None, 0))
            if count > MAX_DROP_FILES:
                raise ValueError("Too many files in one native drop.")
            paths = []
            for index in range(count):
                length = int(self.api.query_file(handle, index, None, 0))
                if not 0 < length <= MAX_PATH_CHARACTERS:
                    continue
                buffer = ctypes.create_unicode_buffer(length + 1)
                copied = int(self.api.query_file(handle, index, buffer, length + 1))
                if copied == length and buffer.value:
                    paths.append(buffer.value)
            if paths and not self.closed:
                self.enqueue(paths)
        except BaseException:
            _log_exception("Could not read or queue a native file drop.")
        finally:
            try:
                self.api.finish_drop(handle)
            except BaseException:
                _log_exception("Could not release a native file-drop handle.")

    def enqueue(self, paths: list[str]) -> None:
        window = self.window()
        if window is None or self.closed:
            return
        token: list[str | None] = [None]

        def deliver():
            self.pending.discard(token[0])
            if self.closed:
                return
            try:
                self.callback(list(paths))
            except Exception:
                # Match Tk's normal callback error reporting, outside WNDPROC.
                owner = self.window()
                if owner is not None:
                    owner.report_callback_exception(*sys.exc_info())

        token[0] = window.after_idle(deliver)
        self.pending.add(token[0])

    def on_destroy(self, event) -> None:
        # The root's bind tag can also see Destroy events from child widgets.
        if event.widget is self.window():
            self.close()

    def close(self, *, native_destroy: bool = False) -> None:
        was_closed = self.closed
        self.closed = True
        try:
            self.api.accept_files(self.hwnd, False)
        except BaseException:
            _log_exception("Could not disable native drops during teardown.")
        removed = not self.installed
        if self.installed:
            try:
                removed = bool(self.api.remove_subclass(
                    self.hwnd, self.api.native_proc, self.subclass_id))
            except BaseException:
                _log_exception("Could not remove the native file-drop subclass.")
        if removed or native_destroy or not self.api.is_window(self.hwnd):
            self.installed = False
            _HOOKS.pop((self.hwnd, self.subclass_id), None)
        # If removal fails while the HWND is live, retain this closed record
        # until WM_NCDESTROY so any late drop handle is still freed safely.
        window = self.window()
        if window is not None and not was_closed:
            for token in tuple(self.pending):
                try:
                    window.after_cancel(token)
                except Exception:
                    pass
            self.pending.clear()
            if self.bind_id:
                try:
                    window.unbind("<Destroy>", self.bind_id)
                except Exception:
                    pass
                self.bind_id = None
            if getattr(window, _WINDOW_ATTRIBUTE, None) is self:
                try:
                    delattr(window, _WINDOW_ATTRIBUTE)
                except Exception:
                    pass


def install_drop(window: Any, callback: Callable[[list[str]], object]) -> bool:
    """Enable file drops on a Tk root/Toplevel; return False on failure.

    Run this on the window's own Tk thread. Repeated calls replace the callback
    instead of installing duplicate hooks. Destroying the root removes its hook
    and cancels queued deliveries. Elevated apps may be unable to receive drops
    from a non-elevated Explorer; this module does not change UIPI permissions.
    """
    if os.name != "nt" or not callable(callback):
        return False
    hook = None
    try:
        existing = getattr(window, _WINDOW_ATTRIBUTE, None)
        if isinstance(existing, _DropHook) and not existing.closed:
            existing.callback = callback
            return True
        window.update_idletasks()
        api = _get_api()
        inner_hwnd = int(window.winfo_id())
        hwnd = int(api.get_ancestor(inner_hwnd, GA_ROOT) or inner_hwnd)
        if not api.is_window(hwnd):
            return False
        process = wintypes.DWORD()
        thread = api.window_thread(hwnd, ctypes.byref(process))
        if thread != api.current_thread() or process.value != api.current_process():
            return False
        hook = _DropHook(window, hwnd, api, callback)
        _HOOKS[(hwnd, hook.subclass_id)] = hook
        hook.bind_id = window.bind("<Destroy>", hook.on_destroy, add="+")
        if not hook.bind_id:
            raise RuntimeError("Tk did not register the root destruction handler.")
        if not api.set_subclass(hwnd, api.native_proc, hook.subclass_id, 0):
            raise ctypes.WinError(ctypes.get_last_error())
        hook.installed = True
        api.accept_files(hwnd, True)
        setattr(window, _WINDOW_ATTRIBUTE, hook)
        return True
    except Exception:
        _log_exception("Native file drops are unavailable; keep the file picker enabled.")
        if hook is not None:
            try:
                hook.close()
            except Exception:
                _log_exception("Could not finish cleaning up an incomplete drop hook.")
        return False
