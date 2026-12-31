"""Teclas que a pessoa pode trocar, no Reels Studio e no Foco. O nome guardado é o mesmo que aparece: ``Ctrl+Alt+F9``."""
from __future__ import annotations

import ctypes
import json
import tkinter as tk
from tkinter import ttk

import reels_prefs

NAMES = {0x20: "Espaço", 0x25: "Esquerda", 0x26: "Cima", 0x27: "Direita", 0x28: "Baixo", 0x2D: "Insert", 0x2E: "Delete", 0x24: "Home",
         0x23: "End", 0x21: "Page Up", 0x22: "Page Down", 0x2C: "Print Screen", 0x13: "Pause", 0x91: "Scroll Lock",
         0x6A: "Num *", 0x6B: "Num +", 0x6D: "Num -", 0x6E: "Num ,", 0x6F: "Num /",
         **{0x60 + number: f"Num {number}" for number in range(10)}, **{0x6F + number: f"F{number}" for number in range(1, 25)},
         **{code: chr(code) for code in (*range(0x30, 0x3A), *range(0x41, 0x5B))}}
CODES = {name: code for code, name in NAMES.items()}
SIGNS = {0x20: "space", 0x25: "Left", 0x26: "Up", 0x27: "Right", 0x28: "Down", 0x2D: "Insert", 0x2E: "Delete", 0x24: "Home", 0x23: "End",
         0x21: "Prior", 0x22: "Next", 0x13: "Pause", 0x91: "Scroll_Lock", 0x6A: "asterisk", 0x6B: "plus", 0x6D: "minus", 0x6E: "comma",
         0x6F: "slash"}
MODS = (("Ctrl", 0x11, 0x4, "Control"), ("Alt", 0x12, 0x20000, "Alt"), ("Shift", 0x10, 0x1, "Shift"))
ALONE = {code for code in NAMES if 0x70 <= code <= 0x87 or code in (0x2C, 0x13, 0x91)}  # não servem para escrever nem para andar
NONE = "Nenhuma"

# página: {ação: (o que faz, tecla de fábrica, outras que também valem)}
TABLE = {
    "corte": {"tocar": ("Tocar ou pausar", "Espaço", ()), "volta": ("Voltar um quadro", "Esquerda", ()),
              "avanca": ("Avançar um quadro", "Direita", ()), "volta1": ("Voltar 1 segundo", "Shift+Esquerda", ()),
              "avanca1": ("Avançar 1 segundo", "Shift+Direita", ()), "dividir": ("Dividir aqui", "S", ("Ctrl+B",)),
              "tirar": ("Tirar o pedaço ou trazer de volta", "Delete", ()), "antes": ("Tirar o que está antes da agulha", "Q", ()),
              "depois": ("Tirar o que está depois da agulha", "W", ()), "desfazer": ("Desfazer", "Ctrl+Z", ()),
              "refazer": ("Refazer", "Ctrl+Y", ("Ctrl+Shift+Z",))},
    "foto": {"desfazer": ("Desfazer", "Ctrl+Z", ()), "refazer": ("Refazer", "Ctrl+Y", ("Ctrl+Shift+Z",)), "salvar": ("Salvar a foto", "Ctrl+S", ()),
             "colar": ("Colar uma foto ou link", "Ctrl+V", ())},
}


def split(text: str) -> tuple[tuple[str, ...], int] | None:
    """("Ctrl", "Alt"), código da tecla. None se não for uma tecla que existe."""
    *mods, name = text.split("+") if not text.endswith("Num +") else [*text[:-5].strip("+").split("+"), "Num +"]
    mods = [mod for mod in mods if mod]
    known = [mod[0] for mod in MODS]
    if name not in CODES or any(mod not in known for mod in mods) or len(set(mods)) != len(mods):
        return None
    return tuple(mod for mod in known if mod in mods), CODES[name]


def joined(mods, code: int) -> str:
    return "+".join([*mods, NAMES[code]])


def of_event(event) -> str | None:
    """A combinação apertada, com o nome guardado. O Caps Lock não muda nada."""
    if event.keycode not in NAMES:
        return None
    return joined([name for name, _key, bit, _sign in MODS if int(event.state) & bit], event.keycode)


def chosen(root) -> dict:
    """{"corte": {ação: tecla}, "foto": …}, com a escolha da pessoa por cima da de fábrica."""
    try:
        saved = json.loads(reels_prefs.get(root, "teclas") or "{}")
    except ValueError:
        saved = {}
    saved = saved if isinstance(saved, dict) else {}
    made = {}
    for page, actions in TABLE.items():
        mine = saved.get(page) if isinstance(saved.get(page), dict) else {}
        made[page] = {name: mine[name] if isinstance(mine.get(name), str) and split(mine[name]) else plain
                      for name, (_text, plain, _more) in actions.items()}
    return made


def put(root, page: str, action: str, key: str) -> str:
    """Guarda a tecla. Devolve o motivo quando não pode."""
    now = chosen(root)
    other = next((name for name, value in now[page].items() if value == key and name != action), None)
    if other:
        return f"{key} já serve para “{TABLE[page][other][0]}”. Escolha outra ou troque aquela primeiro."
    now[page][action] = key
    changed = {place: {name: value for name, value in keys.items() if value != TABLE[place][name][1]} for place, keys in now.items()}
    return "" if reels_prefs.put(root, "teclas", json.dumps(changed, ensure_ascii=False)) else "Não consegui guardar essa opção."


def reset(root) -> bool:
    return reels_prefs.put(root, "teclas", "")


def sequences(key: str) -> list[str]:
    mods, code = split(key)
    start = "".join(f"{sign}-" for name, _key, _bit, sign in MODS if name in mods)
    if 0x41 <= code <= 0x5A:
        return [f"<{start}Key-{chr(code).lower()}>", f"<{start}Key-{chr(code)}>"]
    if 0x30 <= code <= 0x39 or 0x60 <= code <= 0x69:
        return [f"<{start}Key-{NAMES[code][-1]}>"]
    return [f"<{start}Key-{SIGNS.get(code) or NAMES[code]}>"] if code != 0x2C else []


class Keys:
    """Liga as teclas de uma página à janela. ``refresh`` vale na hora, sem reabrir o app."""

    def __init__(self, window, root, page: str, actions: dict, guard):
        self.window, self.root, self.page, self.actions, self.guard = window, root, page, actions, guard
        self.bound, self.map = set(), {}
        self.refresh()

    def refresh(self) -> None:
        now, table = chosen(self.root)[self.page], TABLE[self.page]
        self.map = {}
        for name in self.actions:
            for extra in table[name][2]:
                self.map[extra] = name
        self.map.update({key: name for name, key in now.items() if name in self.actions})  # a escolhida ganha da alternativa
        for key in self.map:
            for sequence in sequences(key):
                if sequence not in self.bound:
                    self.window.bind(sequence, self.pressed, add="+")
                    self.bound.add(sequence)

    def pressed(self, event):
        key = of_event(event)
        name = self.map.get(key)
        if name is None and key and "Shift+" in key:  # letra com Shift vale como a letra, se não tiver outra função
            mods, code = split(key)
            name = self.map.get(joined([mod for mod in mods if mod != "Shift"], code)) if 0x41 <= code <= 0x5A and mods == ("Shift",) else None
        return self.guard(event, self.actions[name]) if name else None

    def text(self, action: str) -> str:
        return next((key for key, name in self.map.items() if name == action and key == chosen(self.root)[self.page][action]), "")


def everywhere(key: str) -> str:
    """Por que esta combinação não serve com outros programas na frente. "" quando serve."""
    mods, code = split(key)
    if key == "Alt+F4":
        return "Alt+F4 fecha os programas. Escolha outra."
    if code in ALONE or len(mods) >= 2 or mods == ("Alt",) and code not in (0x20, 0x25, 0x26, 0x27, 0x28):
        return ""
    return "Essa tecla atrapalharia os outros programas. Use F1 a F12, ou junte com Ctrl+Alt."


class KeyButton(ttk.Button):
    """Mostra a tecla. Clicou, espera a próxima que a pessoa apertar.

    ``use(tecla)`` devolve um aviso quando não serve, ou "". ``waiting(ligado)`` avisa que está esperando.
    """

    def __init__(self, parent, key: str, use, tell, *, waiting=lambda on: None, empty: bool = False, style: str = "Compact.TButton"):
        super().__init__(parent, text=key or NONE, style=style, command=self.listen, width=17)
        self.key, self.use, self.tell, self.waiting, self.empty, self.on = key, use, tell, waiting, empty, False
        self.bind("<KeyPress>", self.pressed)
        self.bind("<FocusOut>", lambda _event: self.finish())
        self.bind("<Destroy>", lambda _event: self.on and self.waiting(False))

    def listen(self) -> None:
        if self.on:
            self.finish()
            return
        self.on = True
        self.configure(text="Aperte a tecla…")
        self.focus_set()
        self.waiting(True)
        self.tell("Aperte a tecla nova. Esc desiste." + (" Backspace deixa sem tecla." if self.empty else ""))

    def finish(self) -> None:
        if self.on:
            self.on = False
            self.configure(text=self.key or NONE)
            self.waiting(False)

    def pressed(self, event):
        if not self.on:
            return None
        if event.keycode == 0x1B:
            self.finish()
            self.tell("")
            return "break"
        if event.keycode == 0x08 and self.empty:
            self.accept("")
            return "break"
        if event.keycode in (0x10, 0x11, 0x12, 0x14, 0x5B, 0x5C, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5):  # ainda falta a tecla principal
            return "break"
        key = self.read(event)
        if key is None:
            self.tell("Essa tecla não dá para usar. Tente outra.")
        else:
            self.accept(key)
        return "break"

    @staticmethod
    def read(event) -> str | None:
        return of_event(event)

    def accept(self, key: str) -> None:
        problem = self.use(key)
        if problem:
            self.tell(problem)  # continua esperando outra
            return
        self.key = key
        if self.winfo_exists():
            self.finish()
        self.tell(f"Pronto: agora é {key}." if key else "Pronto: ficou sem tecla.")


def register(user32, number: int, key: str) -> bool:
    mods, code = split(key)
    flags = 0x4000 | (2 if "Ctrl" in mods else 0) | (1 if "Alt" in mods else 0) | (4 if "Shift" in mods else 0)
    return bool(user32.RegisterHotKey(None, number, ctypes.c_uint(flags), ctypes.c_uint(code)))
