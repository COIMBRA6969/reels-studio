"""Calendário de postagem (motor, sem tela).

A pessoa marca o que vai postar em cada dia e o app lembra. Nada é postado sozinho.
Os itens ficam em <raiz>/Projetos/calendario.json. O aviso com o programa fechado é uma tarefa
agendada do Windows só para aquele item ("ReelsStudio_<id>"), do próprio usuário.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, timedelta
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from threading import Lock, Thread
import uuid
from xml.sax.saxutils import escape

APP_DIR = Path(__file__).resolve().parent
NETWORKS = ("Instagram", "TikTok", "YouTube", "Facebook", "WhatsApp", "Outra")
# Cores que não existem nas paletas do tema, para a troca de tema não mexer nelas.
COLORS = {"Instagram": "#d63384", "TikTok": "#0c9aa6", "YouTube": "#cc2020", "Facebook": "#2f6fdb",
          "WhatsApp": "#1f9d55", "Outra": "#8a6fd1"}
TIP = "Sugestão: escolha uma hora em que quem te segue costuma estar livre, como o almoço ou a noite."
MONTHS = ("janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro",
          "novembro", "dezembro")
WEEKDAYS = ("segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo")  # date.weekday()
MOST_WEEKS = 52
PREFIX = "ReelsStudio_"


class CalendarError(RuntimeError):
    """O arquivo não pôde ser lido ou gravado agora."""


@dataclass
class Item:
    date: str  # AAAA-MM-DD
    time: str  # HH:MM
    network: str = "Instagram"
    title: str = ""
    caption: str = ""
    file: str = ""
    done: bool = False
    remind: bool = False  # avisar mesmo com o programa fechado
    id: str = ""

    @property
    def day(self) -> date:
        return date.fromisoformat(self.date)

    @property
    def when(self) -> datetime:
        return datetime.fromisoformat(f"{self.date}T{self.time}")

    @property
    def name(self) -> str:
        return self.title.strip() or (Path(self.file).stem if self.file else f"Post no {self.network}")


def new_id() -> str:
    return uuid.uuid4().hex[:12]


def path_for(root) -> Path:
    return Path(root) / "Projetos" / "calendario.json"


# ---------- datas escritas pela pessoa ----------
def parse_date(text: str, today: date | None = None) -> date:
    """"31/12/2026", "31/12/26" ou "31/12" (ano atual)."""
    today = today or date.today()
    try:
        parts = [int(part) for part in text.strip().replace("-", "/").replace(".", "/").split("/")]
        if len(parts) == 2:
            parts.append(today.year)
        day, month, year = parts
        chosen = date(year + 2000 if year < 100 else year, month, day)
    except ValueError:
        raise ValueError("Escreva a data assim: 25/12/2026.") from None
    if not 2000 <= chosen.year <= 2100:
        raise ValueError("Confira o ano da data.")
    return chosen


def parse_time(text: str) -> str:
    """"18:30", "18h30", "1830" ou "18" viram "18:30"."""
    clean = text.strip().lower().replace("h", ":").replace(".", ":")
    try:
        if ":" in clean:
            hour, _, minute = clean.partition(":")
        elif len(clean) > 2:
            hour, minute = clean[:-2], clean[-2:]
        else:
            hour, minute = clean, ""
        hour, minute = int(hour), int(minute or 0)
        if not (0 <= hour < 24 and 0 <= minute < 60):
            raise ValueError
    except ValueError:
        raise ValueError("Escreva a hora assim: 18:30.") from None
    return f"{hour:02d}:{minute:02d}"


# ---------- arquivo ----------
def _item(data) -> Item:
    item = Item(date=date.fromisoformat(data["date"]).isoformat(), time=parse_time(data["time"]),
                network=data.get("network") if data.get("network") in NETWORKS else "Outra",
                title=str(data.get("title") or ""), caption=str(data.get("caption") or ""),
                file=str(data.get("file") or ""), done=data.get("done") is True, remind=data.get("remind") is True,
                id=str(data["id"]))
    if not item.id.isalnum():
        raise ValueError("id")
    return item


def _keep_broken(file: Path) -> None:
    """Guarda uma cópia do arquivo estragado, sem passar por cima de cópias anteriores diferentes."""
    content = file.read_bytes()
    number = 1
    while True:
        copy = file.with_name(f"{file.name}.estragado{'' if number == 1 else number}")
        if not copy.exists():
            shutil.copyfile(file, copy)
            return
        if copy.read_bytes() == content:
            return
        number += 1


def load(root) -> list[Item]:
    """Todos os itens, do mais antigo para o mais novo. Arquivo estragado vira cópia .estragado."""
    file = path_for(root)
    try:
        try:
            raw = file.read_text(encoding="utf-8-sig")
        except FileNotFoundError:
            return []
        except UnicodeDecodeError:
            raw = ""
        items, broken = [], False
        try:
            for data in json.loads(raw)["items"]:
                try:
                    items.append(_item(data))
                except (KeyError, TypeError, ValueError, AttributeError):
                    broken = True
        except (ValueError, KeyError, TypeError):
            broken = True
        if broken:
            _keep_broken(file)  # se nem a cópia der, o erro abaixo impede gravar por cima
    except OSError as exc:
        raise CalendarError("Não consegui abrir o calendário agora. Tente de novo.") from exc
    return sorted(items, key=lambda item: (item.date, item.time))


def save(root, items) -> None:
    file = path_for(root)
    partial = None
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", prefix=".calendario_", suffix=".part", dir=file.parent,
                                         delete=False, encoding="utf-8") as output:
            partial = Path(output.name)
            json.dump({"versao": 1, "items": [asdict(item) for item in items]}, output, ensure_ascii=False, indent=1)
        os.replace(partial, file)
    except OSError as exc:
        if partial is not None:
            try:
                partial.unlink(missing_ok=True)
            except OSError:
                pass
        raise CalendarError("Não consegui guardar o calendário. Confira se há espaço no disco.") from exc


def find(items, key: str) -> Item | None:
    return next((item for item in items if item.id == key), None)


def add(root, item: Item, weeks: int = 1) -> list[Item]:
    """Guarda o item; com weeks > 1 ele se repete no mesmo dia da semana (weeks = total de vezes)."""
    items = load(root)
    made = []
    for week in range(max(1, min(MOST_WEEKS, weeks))):
        made.append(replace(item, id=new_id(), date=(item.day + timedelta(weeks=week)).isoformat(),
                            done=item.done and week == 0))
    save(root, items + made)
    return made


def change(root, key: str, **changes) -> Item:
    items = load(root)
    old = find(items, key)
    if old is None:
        raise CalendarError("Esse item não está mais no calendário.")
    new = replace(old, **changes)
    items[items.index(old)] = new
    save(root, items)
    return new


def remove(root, key: str) -> Item | None:
    items = load(root)
    old = find(items, key)
    if old is not None:
        items.remove(old)
        save(root, items)
    return old


def duplicate(root, key: str) -> Item:
    items = load(root)
    old = find(items, key)
    if old is None:
        raise CalendarError("Esse item não está mais no calendário.")
    new = replace(old, id=new_id(), done=False, remind=False)
    save(root, items + [new])
    return new


# ---------- consultas ----------
def week(items, day: date) -> list[Item]:
    """Itens da semana (domingo a sábado) em que o dia está."""
    start = day - timedelta(days=(day.weekday() + 1) % 7)
    return [item for item in items if start <= item.day < start + timedelta(days=7)]


def month(items, year: int, number: int) -> list[Item]:
    prefix = f"{year:04d}-{number:02d}-"
    return [item for item in items if item.date.startswith(prefix)]


def due(items, now: datetime | None = None) -> list[Item]:
    """O que já chegou na hora e ainda não foi postado."""
    now = now or datetime.now()
    return [item for item in items if not item.done and item.when <= now]


def agenda(items, now: datetime | None = None, coming: int = 3) -> tuple[list[Item], list[Item], list[Item]]:
    """(atrasados, o resto de hoje, os próximos) ainda não postados."""
    now = now or datetime.now()
    late = due(items, now)
    ahead = [item for item in items if not item.done and item.when > now]
    today = [item for item in ahead if item.day == now.date()]
    return late, today, [item for item in ahead if item.day > now.date()][:coming]


# ---------- aviso do Windows ----------
def task_name(key: str) -> str:
    return PREFIX + key


def _python(root) -> Path:
    own = Path(root) / "Ferramentas" / "venv" / "Scripts" / "pythonw.exe"
    return own if own.is_file() else Path(sys.executable).with_name("pythonw.exe")


def task_xml(root, item: Item) -> str:
    """Roda uma vez, na hora marcada (ou quando o computador ligar, até um dia depois), e some."""
    arguments = f'"{APP_DIR / "reels_lembrete.pyw"}" {item.id} "{Path(root).resolve()}"'
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Lembrete de postagem do Reels Studio</Description></RegistrationInfo>
  <Triggers><TimeTrigger>
    <StartBoundary>{item.when:%Y-%m-%dT%H:%M:%S}</StartBoundary>
    <EndBoundary>{item.when + timedelta(days=1):%Y-%m-%dT%H:%M:%S}</EndBoundary>
  </TimeTrigger></Triggers>
  <Principals><Principal id="Author"><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <DeleteExpiredTaskAfter>PT0S</DeleteExpiredTaskAfter>
  </Settings>
  <Actions Context="Author"><Exec>
    <Command>{escape(str(_python(root)))}</Command>
    <Arguments>{escape(arguments)}</Arguments>
    <WorkingDirectory>{escape(str(APP_DIR))}</WorkingDirectory>
  </Exec></Actions>
</Task>
"""


def _schtasks(*arguments) -> bool:
    try:
        return subprocess.run(["schtasks.exe", *arguments], stdin=subprocess.DEVNULL, capture_output=True, timeout=30,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def create_task(root, item: Item) -> bool:
    file = None
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".xml", delete=False, encoding="utf-16") as output:
            file = Path(output.name)
            output.write(task_xml(root, item))
        return _schtasks("/create", "/tn", task_name(item.id), "/xml", str(file), "/f")
    except OSError:
        return False
    finally:
        if file is not None:
            file.unlink(missing_ok=True)


def delete_task(key: str) -> bool:
    return _schtasks("/delete", "/tn", task_name(key), "/f")


_TASKS = Lock()


def sync_task(root, key: str) -> bool:
    """Deixa a tarefa do Windows como o item está guardado agora. False se não deu para criar."""
    with _TASKS:
        try:
            item = find(load(root), key)
        except CalendarError:
            return False
        if item is not None and item.remind and not item.done and item.when > datetime.now():
            return create_task(root, item)
        delete_task(key)  # se não existia, tudo bem
        return True


def sync_tasks(root, keys, failed: list) -> Thread:
    """Fora da linha da janela. Em `failed` entram os que não deu para criar."""
    def work() -> None:
        failed.extend(key for key in keys if not sync_task(root, key))

    thread = Thread(target=work)  # não é daemon: termina mesmo se o app fechar logo depois
    thread.start()
    return thread
