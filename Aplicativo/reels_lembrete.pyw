"""Aviso pequeno de postagem, aberto pela tarefa do Windows com o programa fechado.

Uso: reels_lembrete.pyw <id> [pasta do Reels Studio]
"""
from __future__ import annotations

from pathlib import Path
import sys
import tkinter as tk
from tkinter import messagebox, ttk

APP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(APP_DIR))

import reels_calendar as engine
import reels_theme as theme


def build(window: tk.Tk, root: Path, item: engine.Item) -> None:
    theme.set_mode(window, theme.load_preference(root), root)
    theme.window(window, "Reels Studio · Lembrete")
    window.resizable(False, False)
    px = lambda value: theme.px(window, value)
    panel = tk.Frame(window, bg=theme.BG)
    panel.pack(fill="both", expand=True, padx=px(20), pady=px(16))
    head = tk.Frame(panel, bg=theme.BG)
    head.pack(anchor="w")
    tk.Frame(head, bg=engine.COLORS[item.network], width=px(10), height=px(10)).pack(side="left", padx=(0, px(8)))
    tk.Label(head, text=f"Hora de postar no {item.network}" if item.network != "Outra" else "Hora de postar",
             font=theme.SUBTITLE, bg=theme.BG, fg=theme.TEXT).pack(side="left")
    tk.Label(panel, text=item.name, font=theme.BODY, bg=theme.BG, fg=theme.TEXT, justify="left",
             wraplength=px(340)).pack(anchor="w", pady=(px(8), 0))
    tk.Label(panel, text=f"Marcado para {item.day:%d/%m} às {item.time}", font=theme.BODY, bg=theme.BG,
             fg=theme.MUTED).pack(anchor="w")
    actions = tk.Frame(panel, bg=theme.BG)
    actions.pack(fill="x", pady=(px(14), 0))

    def open_app() -> None:
        from reels_abrir import start

        try:
            start("Reels Studio", APP_DIR / "reels_app.pyw", cwd=root)
        except OSError:
            messagebox.showinfo("Reels Studio", "Não consegui abrir. Use o ícone da área de trabalho.", parent=window)
            return
        window.destroy()

    ttk.Button(actions, text="Abrir o Reels Studio", style="Bg.Primary.TButton", command=open_app).pack(side="right")
    ttk.Button(actions, text="Mais tarde", style="Bg.TButton", command=window.destroy).pack(side="left")
    window.bind("<Escape>", lambda _event: window.destroy())
    window.update_idletasks()
    width, height = max(px(400), window.winfo_reqwidth()), window.winfo_reqheight()
    left, top, area_w, area_h = theme.work_area(window)
    window.geometry(f"{width}x{height}+{left + area_w - width - px(24)}+{top + area_h - height - px(56)}")


def main() -> None:
    if len(sys.argv) < 2:
        return
    key = sys.argv[1]
    root = Path(sys.argv[2]) if len(sys.argv) > 2 else (APP_DIR.parent if APP_DIR.name == "Aplicativo" else APP_DIR)
    try:
        item = engine.find(engine.load(root), key)
    except engine.CalendarError:
        item = None
    engine.delete_task(key)  # já rodou: não precisa mais existir
    if item is None or item.done:
        return
    if sys.platform == "win32":
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass
    window = tk.Tk()
    build(window, root, item)
    window.attributes("-topmost", True)
    window.bell()
    window.mainloop()


if __name__ == "__main__":
    main()
