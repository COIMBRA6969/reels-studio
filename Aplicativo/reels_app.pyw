"""Interface local do Reels Studio. Usa o editor instalado no mesmo diretório."""

from contextlib import ExitStack, suppress
from dataclasses import dataclass
from datetime import datetime
from itertools import count
import json
import math
import os
from pathlib import Path
from queue import Empty, Queue
import re
import shutil
import subprocess
import sys
import tempfile
from threading import Thread
from time import monotonic
import tkinter as tk
from tkinter import font as tkfont
from tkinter import filedialog, messagebox, ttk
import traceback

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")  # sem isto o NumPy reserva uns 30 MB por núcleo
os.environ.setdefault("MIMALLOC_PURGE_DELAY", "0")  # os programas que ele abre herdam: devolvem memória na hora

from reels_photos import PHOTO_SUFFIXES
import reels_sheet
import reels_theme as theme
from reels_progress import ProgressEstimator
from reels_caption_options import CaptionOptions, apply_caption_options
import reels_formats
import reels_before_after
import reels_draft
import reels_export
import reels_logo
import reels_post_fit
import reels_names
import reels_places
import reels_prefs
from reels_names import shown as shown_name
import reels_photo_edit
from reels_photo_edit import FILTERS

APP_DIR = Path(__file__).resolve().parent
ROOT = APP_DIR.parent if APP_DIR.name == "Aplicativo" else APP_DIR
VIDEO_SUFFIXES = {".mp4", ".mov"}
VIDEO_FILE_TYPES = [("Vídeos MP4 e MOV", ("*.mp4", "*.mov")),
                    ("Vídeos do iPhone (MOV)", "*.mov"), ("Vídeos MP4", "*.mp4")]
PHOTO_PATTERNS = tuple("*" + extension for extension in sorted(PHOTO_SUFFIXES))
MEDIA_SUFFIXES = VIDEO_SUFFIXES | PHOTO_SUFFIXES
MEDIA_FILE_TYPES = [("Vídeos e fotos", ("*.mp4", "*.mov", *PHOTO_PATTERNS)),
                    ("Fotos", PHOTO_PATTERNS), *VIDEO_FILE_TYPES]
REFERENCE_LINK_HINT = ("Instagram, TikTok, YouTube, Facebook, Pinterest ou X. Ao colar um link público, "
                       "o app baixa o vídeo e começa o roteiro.")
EXPORT_QUALITIES = {"1080p": "Full HD", "4k": "4K"}
# aba: (nome, nome curto para janela estreita, ícone)
TABS = {"home": ("Início", "Início", "home"), "reference": ("Criar roteiro", "Roteiro", "script"),
        "edit": ("Criar um Reel", "Criar Reel", "video"), "gallery": ("Meus Reels", "Meus Reels", "library"),
        "ideas": ("Buscar ideias", "Ideias", "idea"), "photo": ("Editar foto", "Foto", "photo"),
        "cut": ("Cortar vídeo", "Cortar", "cut"), "settings": ("Configurações", "Ajustes", "settings")}
TRANSITION_CHOICES = {"Automática": "auto", "Seca": "seca", "Suave": "suave", "Escurecer": "escurecer",
                      "Clarear": "clarear", "Deslizar": "deslizar", "Zoom": "zoom"}
MUSIC_LEVELS = {
    "suave": ("Suave", 12, 45),
    "equilibrada": ("Equilibrada", 18, 75),
    "presente": ("Mais presente", 28, 95),
}


@dataclass(frozen=True)
class Project:
    name: str
    parts: tuple[Path, ...]
    with_speech: bool
    music: Path | None = None
    ready: Path | None = None
    trims: tuple[tuple[Path, float, float | None], ...] = ()
    normalize_audio: bool = False
    framing: str = "cover"
    highlight: bool = False
    music_level: str = "equilibrada"
    beat_sync: bool = False
    reduce_noise: bool = False
    edit_reference: Path | str | None = None
    visual_parts: tuple[Path, ...] = ()
    resolution: str = "1080p"
    match_caption_style: bool = True
    opening_caption: str = ""
    caption_options: CaptionOptions = CaptionOptions()
    match_look: bool = True
    review_captions: bool = False  # só a janela liga: sem ninguém para responder, o motor ficaria esperando
    color_filter: str = "Original"
    transition: str = "auto"
    small: bool = False  # salvar em 720p
    quality: str = "alta"  # reels_export.QUALITIES
    post: str = ""  # onde vai postar (título de reels_formats); vazio = a última escolha


def project_name(text: str) -> str:
    name = text.strip().rstrip(". ")
    if not name or len(name) > 70 or re.search(r'[<>:"/\\|?*\x00-\x1f]', name):
        raise ValueError("Dê ao vídeo um nome de até 70 caracteres, sem símbolos como /, : ou ?.")
    if re.fullmatch(r"CON|PRN|AUX|NUL|COM[0-9¹²³]|LPT[0-9¹²³]", name.split(".")[0], re.I):
        raise ValueError("Escolha outro nome para o vídeo.")
    return name


def final_path(root: Path, name: str) -> Path:
    return reels_places.videos(root) / f"{name}_EDITADO.mp4"


def name_order(path: Path) -> tuple:
    name = path.name.casefold()
    chunks = re.split(r"([0-9]+)", name)
    return tuple(int(chunk) if index % 2 else chunk for index, chunk in enumerate(chunks)), name, path.name


def part_name(part: Path, index: int) -> str:
    return f"{index:03d}{part.suffix.lower()}"


def stage_name(project: Project, part: Path, index: int) -> str:
    return part.name if project.ready and part.parent == project.ready else part_name(part, index)


def pending_config(root: Path, name: str) -> Path:
    return root / "Projetos" / f"{name}.json"


def automatic_project_name(root: Path) -> str:
    for number in count(1):
        candidate = f"Reels Studio - Reel {number}"
        occupied = (final_path(root, candidate), root / "Brutos" / candidate, pending_config(root, candidate))
        if not any(os.path.lexists(path) for path in occupied):
            return candidate


def remember_project(root: Path, project: Project, cuts: dict, visual_names: list[str] | None = None) -> Path:
    config = pending_config(root, project.name)
    config.parent.mkdir(exist_ok=True)
    information = {"cortes": cuts, "fala": project.with_speech, "nivelar": project.normalize_audio,
                   "musica": str(project.music) if project.music else None, "enquadramento": project.framing,
                   "destaque": project.highlight, "volume_musica": project.music_level,
                   "batida": project.beat_sync, "reduzir_ruido": project.reduce_noise,
                   "resolucao": project.resolution, "legenda_referencia": project.match_caption_style,
                   "texto_abertura": project.opening_caption, "copiar_aparencia": project.match_look,
                   "opcoes_legenda": project.caption_options.to_record(), "filtro": project.color_filter,
                   "transicao": project.transition}
    if project.edit_reference is not None:
        information["referencia"] = {"tipo": "arquivo" if isinstance(project.edit_reference, Path) else "link",
                                    "valor": str(project.edit_reference)}
    if visual_names:
        information["partes_visuais"] = visual_names
    with tempfile.TemporaryDirectory(prefix="guardando_", dir=config.parent) as tmp:
        partial = Path(tmp) / "projeto.json"
        partial.write_text(json.dumps(information, ensure_ascii=False, allow_nan=False), encoding="utf-8")
        partial.replace(config)
    return config


def load_project(root: Path, folder: Path, parts: list[Path]) -> tuple[dict, dict]:
    saved = pending_config(root, folder.name)
    try:
        data = json.loads(saved.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}, {}
    if not isinstance(data, dict) or not isinstance(data.get("cortes"), dict):
        return {}, {}
    cuts = {}
    for part in parts:
        item = data["cortes"].get(part.name)
        if not isinstance(item, dict):
            continue
        start, end = item.get("inicio"), item.get("fim")
        if (type(start) in (int, float) and math.isfinite(start) and start >= 0
                and (end is None or (type(end) in (int, float) and math.isfinite(end) and end > start))):
            cuts[part] = (start, end)
    return data, cuts


def stage(root: Path, project: Project, report) -> Path:
    for name in ("Brutos", "Prontos", "Processados", "Temp"):
        (root / name).mkdir(exist_ok=True)
    destination = root / "Brutos" / project.name
    if final_path(root, project.name).exists():
        raise ValueError("Já existe um vídeo pronto com esse nome. Escolha outro nome.")
    if project.ready is not None:
        if project.ready == destination and destination.is_dir():
            return destination
        raise ValueError("A pasta desta edição mudou. Abra novamente a pasta com as partes.")
    if destination.exists():
        raise ValueError("Já existe uma edição pendente com esse nome. Use ‘Retomar edição’ ou escolha outro nome.")

    # A pasta só aparece para o editor depois que todos os vídeos forem copiados.
    with tempfile.TemporaryDirectory(prefix="importar_", dir=root / "Temp") as temp:
        staged = Path(temp)
        for index, part in enumerate(project.parts, start=1):
            report(f"Copiando arquivo {index} de {len(project.parts)}…")
            suffix = part.suffix.lower()
            if suffix not in MEDIA_SUFFIXES:
                raise ValueError(f"Esse tipo de vídeo ou foto não é aceito: {part.name}")
            try:
                before = part.stat()
            except FileNotFoundError:
                raise ValueError(f"O arquivo {part.name} não está mais no local original. "
                                 "Escolha o arquivo de novo.") from None
            target = staged / part_name(part, index)
            shutil.copyfile(part, target)
            after = part.stat()
            if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise ValueError(f"O arquivo {part.name} ainda está sendo gravado ou copiado. Tente de novo quando terminar.")
        staged.rename(destination)
    return destination


def tinted(image, name: str):
    """Miniatura com o filtro, igual ao que o motor aplica (a mesma tabela, sem escurecer os cantos)."""
    if image is None or name == "Original":
        return image
    return image.convert("RGB").filter(reels_photo_edit._table(name, 100, 0, 0, 0, 0, 0, 0, 0))


def filtered_photo(photo: Path, name: str, folder: Path) -> Path:
    """Cópia temporária da foto já com o filtro; a original não é tocada."""
    from reels_photos import read_photo

    copy = folder / f"{photo.stem}.png"
    with read_photo(photo) as image:
        reels_photo_edit.color(image, reels_photo_edit.Edits(filter=name)).save(copy, "PNG", compress_level=2)
    return copy


def measure_edit_reference(root: Path, reference: Path | str, report) -> dict:
    from reels_reference import build_editing_profile

    report("Analisando o ritmo dos cortes e o formato da referência…")
    try:
        if isinstance(reference, Path):
            return build_editing_profile(reference, root, report)
        from reels_links import LinkReferenceError, local_reference
        try:
            with local_reference(root, reference, report) as downloaded:
                return build_editing_profile(downloaded, root, report)
        except LinkReferenceError as exc:
            raise ValueError("Não consegui baixar a referência. Escolha o vídeo salvo ou outro link.") from exc
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise ValueError(f"Não consegui analisar a referência da edição. {exc}" if isinstance(exc, ValueError)
                         else "Não consegui ler o vídeo de referência. Escolha outro arquivo MP4 ou MOV.") from exc


def opening_caption_seconds(profile: dict) -> float | None:
    shots = profile.get("scene_seconds") or [profile.get("reference_seconds")]
    first = shots[0]
    if not isinstance(first, (int, float)) or not math.isfinite(first) or first < .65:
        return None
    return min(float(first), 8.0)


def measure_reference_caption(root: Path, reference: Path, profile: dict, report) -> dict | None:
    from reels_caption_read import read_opening_caption
    from reels_caption_style import estimate_style, subtitle_style

    sample = opening_caption_seconds(profile)
    if sample is None:
        return None
    try:
        with tempfile.TemporaryDirectory(prefix="estilo_legenda_", dir=root / "Temp") as directory:
            work = Path(directory)
            text = read_opening_caption(root, reference, sample, work)
            style = estimate_style(root, reference, sample, work, text) if text else None
    except (OSError, ValueError, subprocess.SubprocessError):
        style = None
    if style and style.get("confidence", 0) >= .25:
        report(f"Fonte semelhante à referência: {style['font']}.")
        return subtitle_style(style)
    report("A legenda da referência ficou ilegível. Vou usar o estilo do Reels Studio.")
    return None


def read_reference_opening_text(root: Path, reference: Path) -> str:
    from reels_caption_read import read_opening_caption

    sample = opening_caption_seconds(measure_edit_reference(root, reference, lambda _: None))
    if sample is None:
        return ""
    with tempfile.TemporaryDirectory(prefix="revisar_legenda_", dir=root / "Temp") as directory:
        return read_opening_caption(root, reference, sample, Path(directory))


def forward_engine_progress(events: Queue, record: str) -> None:
    try:
        payload = json.loads(record)
    except ValueError:
        return
    if not isinstance(payload, list) or not payload:
        return
    if payload[0] == "duration" and len(payload) == 2:
        seconds = payload[1]
        if type(seconds) in (int, float) and 0 < seconds <= 86400:
            events.put(("edit_duration", seconds))
    elif payload[0] == "render" and len(payload) == 3:
        done, total = payload[1:]
        if type(done) is int and type(total) is int and 0 <= done <= total and total > 0:
            send_export_progress(events, done, total)


def send_export_progress(events: Queue, done: int, total: int) -> None:
    events.put(("edit_progress", ("render", done / total,
                                 f"Exportando o vídeo final… {done * 100 // total}% da exportação")))


def live_folder(root: Path, stack: ExitStack, prefix: str = "aovivo_") -> Path | None:
    """Pasta temporária para conversar com o motor; sem ela, a edição segue igual."""
    try:
        (root / "Temp").mkdir(exist_ok=True)
        return Path(stack.enter_context(tempfile.TemporaryDirectory(
            prefix=prefix, dir=root / "Temp", ignore_cleanup_errors=True)))
    except OSError:
        return None


class PausableClock:
    """Relógio da estimativa: não conta o tempo em que o app espera a pessoa."""

    def __init__(self):
        self.lost = 0.0
        self.since: float | None = None

    def __call__(self) -> float:
        return (self.since if self.since is not None else monotonic()) - self.lost

    def pause(self) -> None:
        if self.since is None:
            self.since = monotonic()

    def resume(self) -> None:
        if self.since is not None:
            self.lost += monotonic() - self.since
            self.since = None


def time_label(seconds: float) -> str:
    minutes, seconds = divmod(math.ceil(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours} h {minutes:02d} min"
    if minutes:
        return f"{minutes} min {seconds:02d} s"
    return f"{seconds} s"


def edit(root: Path, project: Project, events: Queue, *, reference_profile: dict | None = None,
         completion_note: str | None = None) -> None:
    def report(text: str) -> None:
        events.put(("status", text))

    def milestone(phase: str, text=None, fraction=None) -> None:
        events.put(("edit_progress", (phase, fraction, text)))

    def copying(text: str) -> None:
        count = re.match(r"Copiando arquivo (\d+) de (\d+)", text)
        fraction = (int(count[1]) - 1) / int(count[2]) if count else None
        milestone("prepare", text, fraction)

    staged = None
    dst = final_path(root, project.name)
    try:
        python = Path(sys.executable).with_name("python.exe")
        engine = root / "Aplicativo" / "editar_reels.py"
        if not engine.is_file():
            engine = root / "editar_reels.py"
        tools = root / "Ferramentas" / "ffmpeg"
        if not all(p.is_file() for p in (python, engine, tools / "ffmpeg.exe", tools / "ffprobe.exe")):
            raise ValueError("O editor local está incompleto. Instale o Reels Studio de novo.")
        if project.with_speech and not (root / "Modelos" / "small.pt").is_file():
            raise ValueError("O modelo de fala não está instalado. Instale o Reels Studio de novo.")
        if project.music and not project.music.is_file():
            raise ValueError("A música selecionada não está mais no local original. Escolha o arquivo novamente.")
        staged = stage(root, project, copying)
        events.put(("staged", staged))
        requested = {part: (start, end) for part, start, end in project.trims}
        trim_plan = {stage_name(project, part, index): {"inicio": requested[part][0], "fim": requested[part][1]}
                     for index, part in enumerate(project.parts, start=1) if part in requested}
        visual_parts = set(project.visual_parts)
        visual_names = [stage_name(project, part, index) for index, part in enumerate(project.parts, start=1)
                        if part in visual_parts]
        saved = remember_project(root, project, trim_plan, visual_names)
        if project.edit_reference is not None and reference_profile is None:
            milestone("analyze", "Analisando a referência…")
            reference_profile = measure_edit_reference(root, project.edit_reference, report)
        caption_style = None
        if (project.with_speech and project.match_caption_style and reference_profile
                and isinstance(project.edit_reference, Path) and project.edit_reference.suffix.casefold() in VIDEO_SUFFIXES):
            milestone("caption", "Analisando a escrita da legenda da referência…")
            caption_style = measure_reference_caption(root, project.edit_reference, reference_profile, report)
        if project.with_speech and project.caption_options.has_overrides:
            caption_style = apply_caption_options(caption_style, project.caption_options)
        command = [str(python), "-u", str(engine), f"--entrada={staged.name}"]
        if project.resolution != "1080p":
            command.extend(["--resolucao", project.resolution])
        if project.color_filter != "Original":
            command.extend(["--filtro", project.color_filter])
        if project.transition != "auto":
            command.extend(["--transicao", project.transition])
        if not project.with_speech:
            command.append("--sem-fala")
        else:
            if project.normalize_audio:
                command.append("--nivelar-audio")
            if project.reduce_noise:
                command.append("--reduzir-ruido")
            if project.highlight:
                command.append("--legenda-dinamica")
        if project.music:
            level = MUSIC_LEVELS.get(project.music_level, MUSIC_LEVELS["equilibrada"])
            command.extend(["--trilha", str(project.music), "--volume-musica",
                            str(level[1 if project.with_speech else 2])])
        if project.framing == "fit":
            command.extend(["--enquadramento", "inteiro"])
        elif project.framing == "subject":
            command.extend(["--enquadramento", "pessoa"])
        elif project.framing == "cover" and reference_profile is not None:
            command.extend(["--enquadramento", "preencher"])
        if project.beat_sync:
            command.append("--sincronizar-batida")
        env = os.environ.copy()
        env["PATH"] = str(tools) + os.pathsep + env.get("PATH", "")
        reels_prefs.engine_environment(root, env)
        env["PYTHONIOENCODING"] = "utf-8"
        env["REELS_STUDIO_PROGRESS"] = "1"
        env["REELS_PRONTOS"] = str(dst.parent)
        env.pop("REELS_STUDIO_LIVE", None)
        env.pop("REELS_STUDIO_REVIEW", None)
        report("Preparando a edição…")
        last_problem = ""
        decoded_speech = False
        needs_more_speech = False
        part_index, part_total = 1, len(project.parts)
        transcribing = False
        with ExitStack() as stack:
            live = live_folder(root, stack)
            if live is not None:
                env["REELS_STUDIO_LIVE"] = str(live)
                events.put(("live_folder", live))
            live_total = False
            answers = None
            if project.review_captions and project.with_speech:
                answers = live_folder(root, stack, "revisar_")
                if answers is not None:
                    env["REELS_STUDIO_REVIEW"] = str(answers)
            if trim_plan or reference_profile is not None or visual_names or caption_style is not None:
                settings = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="edicao_", dir=root / "Temp")))
            if trim_plan:
                manifest = settings / "cortes.json"
                manifest.write_text(json.dumps(trim_plan, allow_nan=False), encoding="utf-8")
                command.extend(["--cortes", str(manifest)])
            if reference_profile is not None:
                manifest = settings / "referencia.json"
                manifest.write_text(json.dumps(reference_profile, allow_nan=False), encoding="utf-8")
                command.extend(["--perfil-referencia", str(manifest)])
            if caption_style is not None:
                manifest = settings / "estilo_legenda.json"
                manifest.write_text(json.dumps(caption_style, ensure_ascii=False, allow_nan=False), encoding="utf-8")
                command.extend(["--estilo-legenda", str(manifest)])
            if visual_names:
                manifest = settings / "cenas_apoio.json"
                manifest.write_text(json.dumps(visual_names, allow_nan=False), encoding="utf-8")
                command.extend(["--partes-visuais", str(manifest)])
            child = stack.enter_context(subprocess.Popen(
                command, cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace", creationflags=subprocess.CREATE_NO_WINDOW,
            ))
            for line in child.stdout:
                line = line.strip()
                if not line:
                    continue
                if line.startswith("REELS_PROGRESS "):
                    record = line.removeprefix("REELS_PROGRESS ")
                    forward_engine_progress(events, record)
                    if answers is not None and re.match(r'\["review",\s*\d+\]', record):
                        events.put(("caption_review", answers))
                    if live is not None and not live_total:
                        total = re.match(r'\["render",\s*\d+,\s*(\d+)\]', record)
                        if total:
                            live_total = True
                            events.put(("live_total", int(total[1]) / VIDEO_FPS))
                    continue
                whisper = re.match(r"^(\d{1,3})%\s*\|", line)
                if whisper and transcribing:
                    fraction = min(100, int(whisper[1])) / 100
                    suffix = f" · Parte {part_index} de {part_total}" if part_total > 1 else ""
                    milestone("transcribe", f"Transcrevendo a fala… {round(fraction * 100)}% da parte{suffix}",
                              (part_index - 1 + fraction) / part_total)
                    continue
                events.put(("log", line))
                low = line.casefold()
                part = re.search(r"\|\s*Parte (\d+)/(\d+)\b", line)
                cut = re.search(r"cortando trecho (\d+)/(\d+)\b", low)
                if part and 0 < int(part[1]) <= int(part[2]):
                    part_index, part_total = map(int, part.groups())
                    transcribing = False
                    report(f"Preparando a parte {part_index} de {part_total}…")
                elif "carregando whisper" in low:
                    report("Carregando o reconhecimento de fala…")
                elif "transcrevendo" in low:
                    transcribing = True
                    suffix = f" · Parte {part_index} de {part_total}" if part_total > 1 else ""
                    milestone("transcribe", f"Transcrevendo a fala…{suffix}", (part_index - 1) / part_total)
                elif "detectando pausas" in low:
                    transcribing = False
                    report("Localizando as pausas para cortar…")
                elif "reduzindo ru" in low:
                    report("Reduzindo o ruído de fundo da gravação…")
                elif "buscando as batidas" in low:
                    report("Buscando as batidas da música…")
                elif "analisando enquadramento" in low:
                    report("Ajustando o enquadramento da pessoa…")
                elif "preparando foto" in low:
                    milestone("segments", "Preparando a foto…", (part_index - 1) / part_total)
                elif cut and 0 < int(cut[1]) <= int(cut[2]):
                    transcribing = False
                    fraction = (part_index - 1 + (int(cut[1]) - 1) / int(cut[2])) / part_total
                    suffix = f" · Parte {part_index} de {part_total}" if part_total > 1 else ""
                    milestone("segments", f"Montando trecho {cut[1]} de {cut[2]}…{suffix}", fraction)
                elif ("aplicando legendas" in low or "aplicando zoom" in low
                      or "finalizando takes" in low or "exportando" in low or "renderizando" in low):
                    milestone("render", "Exportando o vídeo final…")
                elif "suavizando " in low:
                    report("Suavizando cortes bruscos entre as partes…")
                elif "validando arquivo" in low:
                    milestone("validate", "Conferindo o vídeo pronto…")
                if "nao encontrou palavras" in low or "sem stream de audio" in low:
                    decoded_speech = True
                if "nao contem palavras completas" in low:
                    needs_more_speech = True
                if re.match(r"(ValueError|RuntimeError|FileNotFoundError|FileExistsError|PermissionError|OSError):", line):
                    last_problem = line.split(":", 1)[1].strip()
                    if "falhou (codigo" in last_problem:
                        last_problem = ("Não consegui ler um dos arquivos. Ele pode estar incompleto ou corrompido. "
                                        "Abra os detalhes para ver o erro.")
                if "outra instancia" in low:
                    last_problem = "O editor está processando outro vídeo. Espere ele terminar e tente novamente."
            code = child.wait()
        if code or not dst.is_file():
            if dst.is_file():
                with suppress(OSError):
                    saved.unlink(missing_ok=True)
                events.put(("warning", (dst, "O vídeo está pronto, mas as cópias das partes ficaram em Brutos.")))
                return
            if needs_more_speech:
                last_problem = "O corte deixou a fala incompleta. Abra ‘Ver e cortar’ e aumente o trecho."
            elif decoded_speech:
                last_problem = "Alguma parte está sem fala reconhecível. Escolha ‘Sem fala’ e tente de novo."
            raise ValueError(last_problem or "A edição parou. Abra os detalhes para ver o erro e tente novamente.")
        with suppress(OSError):
            saved.unlink(missing_ok=True)
        note = completion_note
        reference = project.edit_reference

        def finished(note, kind="done") -> None:
            warning = reels_post_fit.fit(root, dst, project.post or reels_post_fit.chosen(root), events)
            warning = " ".join(filter(None, (warning, reels_logo.stamp(root, dst, events)))) or None
            warning = " ".join(filter(None, (warning, reels_export.finish(root, dst, project.small, project.quality,
                                                                          events)))) or None
            warning = " ".join(filter(None, (warning, reels_prefs.copy_ready(root, dst)))) or None
            if warning:
                note = f"{note or 'Vídeo pronto!'} {warning}"
            events.put((kind, (dst, note) if note else dst))

        if (project.match_look and isinstance(reference, Path) and reference.suffix.casefold() in VIDEO_SUFFIXES
                and reference.is_file()):
            if project.color_filter != "Original":  # copiar a cor desfaria o filtro
                note = f"{note or 'Vídeo pronto!'} Mantive o filtro: não copiei a cor e o volume da referência."
                finished(note)
                return
            try:
                report("Copiando a cor e o volume da referência…")
                import reels_compare
                changed = reels_compare.match_in_place(root, reference, dst, report)
            except Exception:
                events.put(("log", traceback.format_exc()))
                finished("Vídeo pronto, mas não consegui copiar a cor e o volume da referência. "
                         "Ele ficou como foi criado.", "warning")
                return
            copied = [name for key, name in (("colour", "a cor"), ("sound", "o volume")) if key in changed]
            if copied:
                note = f"{note or 'Vídeo pronto!'} Copiei da referência {' e '.join(copied)}."
        finished(note)
    except (OSError, ValueError) as exc:
        suffix = " As cópias estão em Brutos e podem ser retomadas." if staged else ""
        events.put(("error", f"{exc}{suffix}"))
    except Exception:
        events.put(("log", traceback.format_exc()))
        events.put(("error", "A edição foi interrompida. Abra os detalhes para ver o erro."))


# Atalhos: só ajustam opções que já existem; arquivos, música e referência ficam como estão.
PRESETS = {
    "referencia": ("Igual à referência",
                   "Copia o ritmo, o enquadramento e o estilo da legenda do vídeo de referência.",
                   {"framing": "auto", "match_caption_style": True, "highlight": True, "beat_sync": False}),
    "falando": ("Falando",
                "Corta pausas, destaca a legenda, reduz o ruído e enquadra a pessoa.",
                {"mode": "fala", "normalize": True, "reduce_noise": True, "highlight": True,
                 "framing": "subject", "music_level": "suave", "beat_sync": False}),
    "fotos": ("Fotos com música",
              "Mostra cada foto inteira, com a música em destaque e as trocas na batida.",
              {"mode": "visual", "framing": "fit", "music_level": "presente", "beat_sync": True}),
    "reacao": ("Foto + reação",
               "Sua foto abre o vídeo e depois vem a reação do vídeo de referência.",
               {"mode": "visual", "framing": "auto", "match_caption_style": True, "beat_sync": False}),
}
PRESET_INTRO = "Ajusta as opções sem tirar os seus arquivos."
FOLDER_HINT = "Os originais ficam no lugar."


def mark_text(seconds: float) -> str:
    minutes, rest = divmod(round(seconds, 1), 60)
    return f"{int(minutes)}:{rest:04.1f}".replace(".", ",")


def clock(seconds: float) -> str:
    minutes, seconds = divmod(int(round(seconds)), 60)
    return f"{minutes}:{seconds:02d}"


def elide(font, text: str, width: int) -> str:
    if font.measure(text) <= width:
        return text
    stem, suffix = os.path.splitext(text)
    suffix = suffix if len(suffix) <= 6 else ""
    stem = stem if suffix else text
    while stem and font.measure(stem + "…" + suffix) > width:
        stem = stem[:-1]
    return stem + "…" + suffix


class Thumbnailer:
    """Gera miniaturas e lê durações em uma única linha de fundo. Não toca no Tk."""

    def __init__(self):
        self.jobs, self.done = Queue(), Queue()
        self.cache: dict = {}
        self.pending: set = set()
        self.thread = None

    @staticmethod
    def key(path: Path):
        try:
            info = path.stat()
        except OSError:
            return None
        return (str(path), info.st_mtime_ns, info.st_size) if info.st_size else None

    def get(self, path: Path, tools: Path):
        """Devolve (imagem, duração) se já existir; senão pede e devolve None."""
        key = self.key(path)
        if key is None:
            return None
        if key in self.cache:
            return self.cache[key]
        if key not in self.pending:
            self.pending.add(key)
            self.jobs.put((key, path, tools))
            if self.thread is None:
                self.thread = Thread(target=self.run, daemon=True)
                self.thread.start()
        return None

    def run(self) -> None:
        while True:
            key, path, tools = self.jobs.get()
            image = duration = None
            try:
                if path.suffix.casefold() in PHOTO_SUFFIXES:
                    from reels_photos import read_photo
                    with read_photo(path, max_edge=480) as photo:
                        image = photo.convert("RGB")
                        image.thumbnail((480, 480))
                else:
                    from reels_preview import media_info, video_frame
                    duration, video = media_info(path, tools)
                    image = video_frame(path, tools, min(1.0, duration / 3), video, max_side=480)
            except Exception:
                pass  # sem miniatura: a lista mostra um quadro vazio
            self.done.put((key, image, duration))

    def drain(self) -> bool:
        changed = False
        while True:
            try:
                key, image, duration = self.done.get_nowait()
            except Empty:
                return changed
            self.pending.discard(key)
            self.cache[key] = (image, duration)
            changed = True


def thumbnail_picture(widget, image, width: int, height: int, *, video=True, plain=False, zone=None):
    """Miniatura com cantos arredondados; sem imagem, um quadro neutro."""
    from PIL import Image, ImageDraw, ImageOps

    if image is None:
        tile = Image.new("RGB", (width, height), theme.RAISED)
        draw = ImageDraw.Draw(tile)
        side = width * .2
        x, y = width / 2, height / 2
        if plain:
            tile = Image.new("RGB", (width, height), theme.INPUT)
        elif video:
            draw.polygon([(x - side * .6, y - side), (x - side * .6, y + side), (x + side, y)], fill=theme.EDGE)
        else:
            draw.ellipse((x - side, y - side, x + side, y + side), fill=theme.EDGE)
        tile = tile.convert("RGBA")
    else:
        tile = ImageOps.fit(image, (width, height), Image.LANCZOS).convert("RGBA")
    if zone is not None:  # tracejado: fora dele, os botões do app ficam por cima
        draw = ImageDraw.Draw(tile)
        left, top = round(width * zone[0]), round(height * zone[1])
        right, bottom = round(width * (1 - zone[2])), round(height * (1 - zone[3]))
        dash, thick = max(4, theme.px(widget, 6)), max(1, theme.px(widget, 1))
        for colour, shift in (("#000000", thick), ("#ffffff", 0)):
            for x in range(left, right, dash * 2):
                for y in (top, bottom):
                    draw.line((x + shift, y + shift, min(x + dash, right) + shift, y + shift), fill=colour, width=thick)
            for y in range(top, bottom, dash * 2):
                for x in (left, right):
                    draw.line((x + shift, y + shift, x + shift, min(y + dash, bottom) + shift), fill=colour, width=thick)
    tile.putalpha(theme.rounded(width, height, theme.px(widget, 6), "#ffffff").getchannel("A"))
    return theme.photo(widget, tile)


def copied_media(folder: Path) -> Path | None:
    """Vídeo ou foto copiado no Explorador; imagem copiada de um site vira arquivo em `folder`."""
    from PIL import ImageGrab
    try:
        names = ImageGrab.grabclipboard()
    except (OSError, ValueError, NotImplementedError):
        return None
    if hasattr(names, "save"):
        folder.mkdir(exist_ok=True)
        try:
            names.convert("RGB").save(folder / "foto_colada.png")
        except (OSError, ValueError):
            return None
        return folder / "foto_colada.png"
    if not isinstance(names, list):
        return None
    return next((Path(name) for name in names if Path(name).suffix.lower() in MEDIA_SUFFIXES | {".m4v", ".webm", ".mkv"}
                 and Path(name).is_file()), None)


def wrap_row(frame: tk.Frame, width: int, gap: int) -> None:
    """Botões em linha que passam para a de baixo quando não cabem."""
    items = frame.winfo_children()
    tall = max((item.winfo_reqheight() for item in items), default=1)
    x = y = 0
    for item in items:
        wide = item.winfo_reqwidth()
        if x and x + wide > width:
            x, y = 0, y + tall + gap
        item.place(x=x, y=y + (tall - item.winfo_reqheight()) // 2)
        x += wide + gap
    if int(str(frame.cget("height"))) != y + tall:
        frame.configure(height=y + tall)


def idea_picture(widget, image, width: int, height: int, item):
    """Capa de um vídeo da busca com rede, visualizações e duração por cima."""
    from PIL import Image, ImageDraw, ImageFont, ImageOps

    if item is None or image is None:
        tile = Image.new("RGBA", (width, height), theme.RAISED)
        if item is not None:
            draw, side = ImageDraw.Draw(tile), width * .12
            x, y = width / 2, height / 2
            draw.polygon([(x - side * .7, y - side), (x - side * .7, y + side), (x + side, y)], fill=theme.EDGE)
    else:
        tile = ImageOps.fit(image, (width, height), Image.LANCZOS, centering=(.5, .4)).convert("RGBA")
    if item is not None:
        px = lambda value: theme.px(widget, value)
        try:
            font = ImageFont.truetype("segoeuib.ttf", px(12))
        except OSError:
            font = ImageFont.load_default()

        def badge(text: str, right: bool, bottom: bool, play: bool = False) -> None:
            mark = px(12) if play else 0
            wide, tall = round(font.getlength(text)) + mark + px(12), px(20)
            back = Image.new("RGBA", (wide, tall), "#101014")
            back.putalpha(theme.rounded(wide, tall, px(6), "#ffffff").getchannel("A").point(lambda alpha: alpha * 205 // 255))
            draw = ImageDraw.Draw(back)
            if play:
                draw.polygon([(px(6), px(6)), (px(6), px(14)), (px(13), px(10))], fill="#ffffff")
            draw.text((px(6) + mark, tall / 2), text, font=font, fill="#ffffff", anchor="lm")
            tile.alpha_composite(back, (width - wide - px(6) if right else px(6), height - tall - px(6) if bottom else px(6)))

        badge(item.service, False, False)
        if item.score:
            badge(item.score, False, True, play=bool(item.views))
        if item.seconds:
            badge(f"{int(item.seconds) // 60}:{int(item.seconds) % 60:02d}", True, True)
    tile.putalpha(theme.rounded(width, height, theme.px(widget, 10), "#ffffff").getchannel("A"))
    return theme.photo(widget, tile)


STEP_NAMES = {"prepare": "Preparando os arquivos", "analyze": "Analisando a referência",
              "caption": "Lendo a legenda", "transcribe": "Ouvindo a fala", "segments": "Montando os trechos",
              "render": "Montando o vídeo", "validate": "Conferindo o vídeo"}
LIVE_FPS = 4  # quadros por segundo de vídeo que o motor grava para a prévia ao vivo
VIDEO_FPS = 30


class LiveView:
    """Mostra no centro da tela o que está sendo feito enquanto o Reel é criado."""

    def __init__(self, studio: "Studio", parent: tk.Frame):
        self.studio = studio
        self.panel = tk.Frame(parent, bg=theme.CARD)
        self.title = tk.StringVar(master=studio.window)
        self.detail = tk.StringVar(master=studio.window)
        studio.label(self.panel, variable=self.title, bold=True).pack(fill="x")
        studio.label(self.panel, variable=self.detail, color=theme.MUTED).pack(fill="x")
        self.list = tk.Frame(self.panel, bg=theme.CARD)
        self.list.pack(fill="x", pady=(studio.px(4), 0))
        self.rows: list[tk.Label] = []
        self.active = False
        self.after = None
        self.reset()

    def reset(self) -> None:
        self.plan, self.phase, self.part = [], "", 0
        self.folder: Path | None = None
        self.picture = None  # quadro ao vivo já decodificado
        self.index = 0
        self.total = 0.0
        self.speech = True

    def start(self, plan, with_speech: bool) -> None:
        self.stop()
        self.reset()
        self.plan, self.phase, self.speech, self.active = list(plan), plan[0], with_speech, True
        for row in self.rows:
            row.destroy()
        self.rows = [self.studio.label(self.list) for _ in self.plan]
        self.paint()
        self.tick()

    def stop(self) -> None:
        self.active = False
        self.folder = self.picture = None
        if self.after is not None:
            self.studio.window.after_cancel(self.after)
            self.after = None

    def update(self, phase: str | None = None, text: str | None = None) -> None:
        if not self.active:
            return
        found = re.search(r"[Pp]arte (\d+) de (\d+)", text or "")
        if found:
            self.part = int(found[1])
        if phase in self.plan:
            self.phase = phase
        self.paint()

    def watch(self, folder: Path | None) -> None:
        if self.active:
            self.folder = folder
            if folder is not None:
                self.index = 0

    def name(self, phase: str) -> str:
        if phase == "segments" and self.speech:
            return "Cortando as pausas"
        return STEP_NAMES.get(phase, phase)

    def paint(self) -> None:
        current = self.plan.index(self.phase) if self.phase in self.plan else 0
        short = self.studio.body_height < self.studio.px(470)
        for index, (row, phase) in enumerate(zip(self.rows, self.plan)):
            mark, color, weight = (("✓", theme.GOOD, "normal") if index < current else
                                   ("●", theme.TEXT, "bold") if index == current else ("○", theme.MUTED, "normal"))
            text = f"{mark}  {self.name(phase)}"
            if short:
                text += f"  ({index + 1} de {len(self.plan)})"
            row.configure(text=text, fg=color, font=(theme.FONT, 10, weight))
            if short and index != current:
                row.pack_forget()
            elif not row.winfo_manager():
                after = [other for other in self.rows[:index] if other.winfo_manager()]
                before = [other for other in self.rows[index + 1:] if other.winfo_manager()]
                options = {"after": after[-1]} if after else {"before": before[0]} if before else {}
                row.pack(fill="x", **options)
        self.studio.paint_stage()

    def tick(self) -> None:
        self.after = None
        if not self.active:
            return
        if self.folder is not None:
            self.read_frame()
        self.after = self.studio.window.after(250, self.tick)

    def read_frame(self) -> None:
        """Lê o penúltimo quadro: o último pode ainda estar sendo gravado."""
        try:
            with os.scandir(self.folder) as entries:
                names = [entry.name for entry in entries
                         if entry.name.startswith("aovivo_") and entry.name.endswith(".jpg")]
            if len(names) < 2:
                return
            name = sorted(names)[-2]
            index = int(name[7:-4])
            if index == self.index:
                return
            from io import BytesIO
            from PIL import Image
            data = (self.folder / name).read_bytes()
            with Image.open(BytesIO(data)) as opened:
                picture = opened.convert("RGB")
        except (OSError, ValueError, SyntaxError):
            return
        self.picture, self.index = picture, index
        self.studio.paint_stage()

    def current_part(self) -> Path | None:
        parts = self.studio.parts
        if not parts:
            return None
        return parts[min(max(self.part, 1), len(parts)) - 1]

    def describe(self) -> None:
        if self.picture is not None:
            now = clock(self.index / LIVE_FPS)
            self.title.set(f"● Ao vivo · {now} de {clock(self.total)}" if self.total else f"● Ao vivo · {now}")
            self.detail.set("É assim que o seu vídeo está ficando.")
            return
        part = self.current_part()
        self.title.set(elide(self.studio.list_font, part.name, self.studio.px(170)) if part else "Criando o seu Reel")
        self.detail.set(f"Parte {self.part} de {len(self.studio.parts)}" if self.part and len(self.studio.parts) > 1
                        else "A prévia ao vivo aparece na montagem.")


LEVELS = {"parecido": ("✓ Parecido", "GOOD"), "quase": ("≈ Quase", "ERROR"), "diferente": ("✗ Diferente", "ERROR")}


class CompareWindow:
    """Comparação de um Reel pronto com a referência. Os trabalhos lentos rodam fora do Tk, um por vez."""

    def __init__(self, studio: "Studio", reference: Path, result: Path):
        self.studio, self.reference, self.result = studio, reference, result
        self.events: Queue = Queue()
        self.job: str | None = None
        self.closed = False
        self.comparison = self.adjusted = self.before = None
        self.folder: Path | None = None
        px = studio.px
        self.window = window = reels_sheet.Sheet(studio.window)
        theme.window(window, "Comparar com a referência")
        window.protocol("WM_DELETE_WINDOW", self.close)
        window.bind("<Escape>", lambda _event: self.close())

        actions = tk.Frame(window, bg=theme.BG)
        actions.pack(side="bottom", fill="x", padx=px(16), pady=(0, px(16)))
        self.folder_btn = studio.button(actions, "Abrir pasta", lambda: studio.open(self.result.parent),
                                        style="Bg.Ghost.TButton")
        self.folder_btn.pack(side="left")
        self.adjust_btn = studio.button(actions, "Ajustar cor e volume", self.adjust, style="Bg.Primary.TButton")
        self.side_btn = studio.button(actions, "Assistir lado a lado", self.watch, style="Bg.TButton")
        self.side_btn.pack(side="right")
        foot = tk.Frame(window, bg=theme.BG)
        foot.pack(side="bottom", fill="x", padx=px(16), pady=(px(8), px(8)))
        self.status = tk.StringVar(master=window, value="Preparando a comparação…")
        self.status_label = studio.flow(foot, variable=self.status, color=theme.TEXT, bg=theme.BG, bold=True)
        self.status_label.pack(fill="x")
        self.progress = ttk.Progressbar(foot, mode="indeterminate", style="Horizontal.TProgressbar")

        page = self.page = theme.ScrollPage(window)
        page.pack(fill="both", expand=True)
        outer = tk.Frame(page.inner, bg=theme.BG)
        outer.pack(fill="both", expand=True, padx=px(16), pady=(px(16), 0))
        studio.label(outer, "Comparar com a referência", size=16, bg=theme.BG, bold=True).pack(anchor="w")
        studio.flow(outer, "O seu vídeo original é mantido. Legendas e o conteúdo das cenas não são avaliados.",
                    bg=theme.BG).pack(fill="x", pady=(px(4), px(12)))
        columns = tk.Frame(outer, bg=theme.BG)
        columns.pack(fill="both", expand=True)
        columns.grid_columnconfigure(1, weight=1)
        columns.grid_rowconfigure(0, weight=1)

        videos = theme.Card(columns, padx=12, pady=12)
        videos.grid(row=0, column=0, sticky="nsew", padx=(0, px(12)))
        self.pictures = []
        for column, (title, path) in enumerate((("Referência", reference), ("Seu Reel", result))):
            studio.label(videos.body, title, bold=True).grid(row=0, column=column, sticky="w",
                                                             padx=(0 if column == 0 else px(12), 0))
            picture = tk.Label(videos.body, bg=theme.CARD, borderwidth=0)
            picture.grid(row=1, column=column, padx=(0 if column == 0 else px(12), 0), pady=px(8))
            picture.bind("<<ReelsTheme>>", lambda _event: self.paint_videos(force=True))
            self.pictures.append([picture, path, None])
        self.names = [studio.label(videos.body, "", color=theme.MUTED) for _ in range(2)]
        for column, label in enumerate(self.names):
            label.grid(row=2, column=column, sticky="w", padx=(0 if column == 0 else px(12), 0))

        results = theme.Card(columns, padx=16, pady=14)
        results.grid(row=0, column=1, sticky="nsew")
        self.summary = tk.StringVar(master=window, value="Medindo os dois vídeos…")
        studio.flow(results.body, variable=self.summary, color=theme.TEXT, bold=True).pack(fill="x")
        self.rows = tk.Frame(results.body, bg=theme.CARD)
        self.rows.pack(fill="both", expand=True)

        self.paint_videos(force=True)
        self.sync()
        width, height = 940, 700
        theme.fit(window, width, height, parent=studio.window)
        window.minsize(min(px(760), window.winfo_screenwidth() - 32), min(px(480), window.winfo_screenheight() - 96))
        self.side_btn.focus_set()
        self.start("compare", lambda report: self.compare_module().compare(studio.root, reference, result, report))
        self.poll()

    @staticmethod
    def compare_module():
        import reels_compare
        return reels_compare

    def alive(self) -> bool:
        return not self.closed

    def paint_videos(self, force=False) -> None:
        studio = self.studio
        size = (studio.px(128), studio.px(228))
        for index, entry in enumerate(self.pictures):
            label, path, seen = entry
            found = studio.thumbnails.get(path, studio.tools)
            image = found[0] if found else None
            if force or id(image) != seen:
                entry[2] = id(image)
                label.picture = thumbnail_picture(studio.window, image, *size)
                label.configure(image=label.picture)
            if index < len(self.names):
                self.names[index].configure(text=elide(studio.list_font, path.name, size[0]))

    def start(self, kind: str, work) -> None:
        if self.job is not None or self.closed:
            return
        self.job = kind
        self.status_label.configure(fg=theme.TEXT)
        self.progress.pack(fill="x", pady=(self.studio.px(8), 0))
        self.progress.start(40)
        self.sync()
        events = self.events

        def run() -> None:
            try:
                events.put(("done", work(lambda text: events.put(("progress", str(text))))))
            except Exception as error:
                events.put(("failed", (error, traceback.format_exc())))
            finally:
                if self.closed and kind == "side":
                    self.clean()

        # A cópia ajustada é um arquivo da pessoa: o programa só encerra depois de ela terminar.
        Thread(target=run, daemon=kind != "correct").start()

    def sync(self) -> None:
        ready = self.job is None and self.comparison is not None
        self.studio.enabled(self.side_btn, ready)
        self.studio.enabled(self.adjust_btn, ready)
        if ready and self.comparison["fixable"] and self.adjusted is None:
            if not self.adjust_btn.winfo_manager():
                self.adjust_btn.pack(side="right", padx=(self.studio.px(8), 0), before=self.side_btn)
        elif self.job != "correct":
            self.adjust_btn.pack_forget()

    def adjust(self) -> None:
        if self.comparison is None or self.adjusted is not None:
            return
        comparison, root = self.comparison, self.studio.root

        def work(report):
            module = self.compare_module()
            adjusted = module.correct(root, comparison, report)
            report("Comparando a versão ajustada…")
            return adjusted, module.compare(root, comparison["reference"], adjusted, report)

        self.start("correct", work)

    def watch(self) -> None:
        if self.comparison is None:
            return
        if self.folder is None:
            self.folder = Path(tempfile.mkdtemp(prefix="reels_lado_"))
            self.studio.temp_folders.append(self.folder)
        output = self.folder / f"lado_{'ajustado' if self.adjusted else 'original'}.mp4"
        if output.is_file():
            self.studio.video_preview(output)
            return
        root, reference, result = self.studio.root, self.reference, self.adjusted or self.result
        partial = output.with_name("parcial_" + output.name)

        def work(report):
            report("Montando os dois vídeos lado a lado…")
            self.compare_module().side_by_side(root, reference, result, partial)
            partial.replace(output)
            return output

        self.start("side", work)

    def poll(self) -> None:
        if self.closed:
            return
        try:
            while True:
                kind, value = self.events.get_nowait()
                if kind == "progress":
                    self.status.set(value)
                    continue
                job, self.job = self.job, None
                self.progress.stop()
                self.progress.pack_forget()
                if kind == "failed":
                    self.fail(job, *value)
                elif job == "compare":
                    self.comparison = value
                    self.show(value)
                    self.status.set("Comparação pronta.")
                elif job == "correct":
                    self.adjusted, after = value
                    self.before, self.comparison = self.comparison, after
                    self.show(after, self.before)
                    self.pictures[1][1] = self.adjusted
                    self.paint_videos(force=True)
                    self.status.set(f"Cópia ajustada salva: {self.adjusted.name}. O original continua igual.")
                    if self.studio.pages["gallery"].winfo_manager():
                        self.studio.refresh_gallery()
                else:
                    self.status.set("Referência à esquerda, seu Reel à direita.")
                    self.studio.video_preview(value)
                self.sync()
        except Empty:
            pass
        self.paint_videos()
        self.window.after(100, self.poll)

    def fail(self, job: str, error: Exception, details: str) -> None:
        self.studio.history.append(details)
        self.studio.refresh_details()
        try:
            known = isinstance(error, self.compare_module().CompareError)
        except ImportError:
            known = False
        message = str(error) if known else "Algo não deu certo. Veja os Detalhes na tela principal."
        self.status_label.configure(fg=theme.ERROR)
        self.status.set(f"⚠ Erro: {message}")
        if job == "compare":
            self.summary.set("Não foi possível comparar estes dois vídeos.")

    def show(self, comparison: dict, before: dict | None = None) -> None:
        studio, px = self.studio, self.studio.px
        self.summary.set(comparison["summary"])
        for child in self.rows.winfo_children():
            child.destroy()
        old = {item.key: item for item in before["items"]} if before else {}
        for item in comparison["items"]:
            tk.Frame(self.rows, bg=theme.BORDER, height=1).pack(fill="x", pady=(px(8), px(8)))
            head = tk.Frame(self.rows, bg=theme.CARD)
            head.pack(fill="x")
            studio.label(head, item.title, bold=True).pack(side="left")
            text, color = LEVELS.get(item.level, (item.level, "MUTED"))
            studio.label(head, text, color=getattr(theme, color), bold=True).pack(side="right")
            if item.key in old:
                was = LEVELS.get(old[item.key].level, (old[item.key].level, ""))[0]
                studio.label(head, f"Antes: {was}  →  Agora:", color=theme.MUTED).pack(side="right", padx=(0, px(8)))
            studio.flow(self.rows, f"Referência: {item.reference}   ·   Seu: {item.mine}").pack(fill="x")
            studio.flow(self.rows, item.advice, color=theme.TEXT).pack(fill="x")

    def clean(self) -> None:
        if self.folder is not None:
            shutil.rmtree(self.folder, ignore_errors=True)

    def close(self) -> None:
        if self.closed:
            return
        if self.job == "correct" and not messagebox.askyesno(
                "Ajuste em andamento", "A cópia ajustada ainda está sendo feita e será salva mesmo assim. "
                "Fechar esta janela?", parent=self.window):
            return
        self.closed = True
        if self.job != "side":
            self.clean()
        self.window.destroy()


def clip_lines(font, text: str, width: int, lines: int = 2) -> str:
    """Quebra o título em poucas linhas, com reticências no fim."""
    words, result, current = text.split(), [], ""
    for index, word in enumerate(words):
        trial = f"{current} {word}".strip()
        if current and font.measure(trial) > width:
            result.append(current)
            current = word
            if len(result) == lines - 1:
                current = " ".join(words[index:])
                break
        else:
            current = trial
    result.append(current)
    fitted = []
    for line in result[:lines]:
        if font.measure(line) > width:
            while line and font.measure(line + "…") > width:
                line = line[:-1]
            line = line.rstrip() + "…"
        fitted.append(line)
    return "\n".join(fitted + [""] * (lines - len(fitted)))


class IdeasPage:
    """Busca de vídeos curtos por tema, para escolher uma referência."""

    def __init__(self, studio: "Studio", page: tk.Frame):
        self.studio = studio
        px = studio.px
        self.ticket = None
        self.items: list = []
        self.cards: list[tk.Frame] = []
        self.columns = 0
        self.copy_until, self.copied, self.copied_links = 0.0, "", set()
        self.copy_watching = False
        window = studio.window
        self.theme_text = tk.StringVar(master=window)
        self.order = tk.StringVar(master=window, value="em alta")
        self.status = tk.StringVar(master=window)
        self.niche: str | None = None
        self.card_width = 0

        top = tk.Frame(page, bg=theme.BG)
        top.pack(fill="x", padx=px(16), pady=(px(14), px(10)))
        studio.label(top, "Buscar ideias", size=16, bg=theme.BG, bold=True).pack(side="left")
        studio.label(top, "Use um link, uma foto ou um vídeo, ou escolha um nicho.", color=theme.MUTED,
                     bg=theme.BG).pack(side="left", padx=(px(12), 0), pady=(px(6), 0))
        panel = theme.Card(page, padx=14, pady=12)
        panel.pack(fill="x", padx=px(16))
        row = tk.Frame(panel.body, bg=theme.CARD)
        row.pack(fill="x")
        self.button = studio.button(row, "Buscar", self.search, style="Primary.TButton")
        self.button.pack(side="right")
        self.file_btn = studio.button(row, "Foto ou vídeo", self.choose_video)
        self.file_btn.pack(side="right", padx=px(8))
        self.paste_btn = studio.button(row, "Colar", self.paste_link)
        self.paste_btn.pack(side="right", padx=(px(8), 0))
        theme.tooltip(self.paste_btn, "Cola o link, a foto ou o vídeo que você copiou.")
        theme.tooltip(self.file_btn, "O app descobre o tema e acha parecidos. Também dá para arrastar o arquivo para cá.")
        self.entry = ttk.Entry(row, textvariable=self.theme_text, font=(theme.FONT, 11), width=10)
        self.entry.pack(side="left", fill="both", expand=True)
        self.entry.bind("<Return>", lambda _event: self.search())
        hint = self.placeholder = tk.Label(self.entry, text="Escreva um tema ou cole o link de um vídeo",
                                           bg=theme.INPUT, fg=theme.MUTED, font=(theme.FONT, 11), borderwidth=0)
        hint.bind("<Button-1>", lambda _event: self.entry.focus_set())
        hint.bind("<Button-3>", lambda event: self.entry.event_generate("<Button-3>", x=event.x, y=event.y,
                                                                        rootx=event.x_root, rooty=event.y_root))

        def show_hint(*_changed) -> None:
            if hasattr(self, "elsewhere"):
                self.name_elsewhere()
            if self.theme_text.get():
                hint.place_forget()
            else:
                hint.place(x=px(10), rely=.5, anchor="w")

        self.theme_text.trace_add("write", show_hint)
        show_hint()

        row = tk.Frame(panel.body, bg=theme.CARD)
        row.pack(fill="x", pady=(px(10), 0))
        self.niche_btn = studio.button(row, "Em alta · Todos os nichos  ▾", self.toggle_niches)
        self.niche_btn.pack(side="left")
        self.niche_list = self.draw_niches(page)
        for name in ("Pinterest", "Instagram", "TikTok"):
            button = studio.button(row, name, lambda where=name: self.browse(where), style="Ghost.TButton")
            button.pack(side="right", padx=(px(6), 0))
            theme.tooltip(button, "Abre a busca no navegador. Copie o link do vídeo que gostar: ele aparece aqui sozinho.")
        self.elsewhere = tk.StringVar(master=window, value="Ver também no")
        studio.label(row, variable=self.elsewhere, color=theme.MUTED).pack(side="right")

        foot = tk.Frame(page, bg=theme.BG)
        foot.pack(fill="x", padx=px(16), pady=(px(10), px(4)))
        self.status_line = studio.flow(foot, variable=self.status, color=theme.TEXT, bg=theme.BG)
        self.status_line.pack(fill="x")
        self.progress = ttk.Progressbar(foot, mode="indeterminate", style="Horizontal.TProgressbar")
        self.related = tk.Frame(foot, bg=theme.BG, height=1)
        self.related.bind("<Configure>", lambda event: wrap_row(self.related, event.width, self.studio.px(6)))

        self.scroll = theme.ScrollPage(page)
        self.scroll.pack(fill="both", expand=True)
        self.grid = tk.Frame(self.scroll.inner, bg=theme.BG)
        self.grid.pack(fill="x", padx=(px(16), px(6)), pady=(px(4), px(6)))
        self.empty = tk.Frame(self.grid, bg=theme.BG)
        mark = tk.Label(self.empty, bg=theme.BG, borderwidth=0)
        picture = theme.icon(mark, "idea", "MUTED", 40)
        if picture is not None:
            mark.configure(image=picture)
            mark.pack()
        studio.label(self.empty, "Sem ideia? Escolha um nicho", size=12, bg=theme.BG, bold=True).pack(pady=(px(6), px(2)))
        studio.label(self.empty, "Os vídeos que estão em alta aparecem aqui.", color=theme.MUTED, bg=theme.BG).pack()
        studio.button(self.empty, "Escolher um nicho", self.toggle_niches, style="Bg.Primary.TButton").pack(pady=(px(12), 0))
        self.empty.grid(row=0, column=0, pady=px(40))
        self.grid.grid_columnconfigure(0, weight=1)
        self.scroll.canvas.bind("<Configure>", lambda _event: self.place(), add="+")

    def show_related(self, tags: list[str]) -> None:
        """Assuntos tirados das hashtags dos vídeos achados; clicar procura por eles."""
        for child in self.related.winfo_children():
            child.destroy()
        if not tags:
            self.related.pack_forget()
            return
        self.studio.label(self.related, "Assuntos parecidos", color=theme.MUTED, bg=theme.BG).place(x=0, y=0)
        for tag in tags:
            self.studio.button(self.related, f"#{tag}", lambda chosen=tag: self.pick_tag(chosen),
                               style="Bg.Niche.TButton").place(x=0, y=0)
        self.related.pack(fill="x", pady=(self.studio.px(8), 0))
        self.related.update_idletasks()
        wrap_row(self.related, self.related.winfo_width(), self.studio.px(6))

    def pick_tag(self, tag: str) -> None:
        self.mark_niche(None)
        self.theme_text.set(tag)
        self.search()

    def choose_video(self) -> None:
        name = filedialog.askopenfilename(parent=self.studio.window, title="Escolher foto ou vídeo parecido",
                                          filetypes=[("Fotos e vídeos", ("*.mp4", "*.mov", "*.m4v", "*.webm", "*.mkv",
                                                                         *PHOTO_PATTERNS))])
        if name:
            self.search(Path(name))

    def draw_niches(self, page: tk.Frame) -> theme.Card:
        """Lista que abre sobre a tela: ordem, busca pelo nome e os nichos separados por grupo."""
        from reels_discover import NICHE_GROUPS, NICHES
        panel, px = theme.Card(page, padx=10, pady=10), self.studio.px
        self.order_buttons = []
        self.studio.label(panel.body, "Mostrar", color=theme.MUTED).grid(row=0, column=0, sticky="w", padx=px(4))
        for column, (value, title) in enumerate((("em alta", "Em alta"), ("populares", "Mais vistos"))):
            button = ttk.Radiobutton(panel.body, text=title, value=value, variable=self.order, command=self.reorder,
                                     style="Segment.TRadiobutton")
            button.grid(row=1, column=column, sticky="ew", padx=px(2), pady=(px(4), px(8)))
            self.order_buttons.append(button)
        self.studio.label(panel.body, "Achar nicho pelo nome", color=theme.MUTED).grid(
            row=0, column=2, columnspan=3, sticky="w", padx=px(4))
        self.niche_text = tk.StringVar(master=self.studio.window)
        self.niche_entry = ttk.Entry(panel.body, textvariable=self.niche_text, font=(theme.FONT, 10), width=10)
        self.niche_entry.grid(row=1, column=2, columnspan=3, sticky="ew", padx=px(2), pady=(px(4), px(8)))
        self.niche_entry.bind("<Return>", lambda _event: self.pick_first())
        groups = tk.Frame(panel.body, bg=theme.CARD)
        groups.grid(row=2, column=0, columnspan=5, sticky="ew")
        self.group_buttons = {}
        for index, group in enumerate(NICHE_GROUPS):
            button = self.studio.button(groups, group, lambda chosen=group: self.open_group(chosen), style="Item.TButton")
            button.grid(row=index // 5, column=index % 5, sticky="ew", padx=px(2), pady=px(1))
            self.group_buttons[group] = button
        for column in range(5):
            panel.body.grid_columnconfigure(column, weight=1, uniform="niche", minsize=px(146))
            groups.grid_columnconfigure(column, weight=1, uniform="niche")
        tk.Frame(panel.body, bg=theme.BORDER, height=1).grid(row=3, column=0, columnspan=5, sticky="ew", padx=px(4), pady=px(8))
        self.niche_area = tk.Frame(panel.body, bg=theme.CARD)
        self.niche_area.grid(row=4, column=0, columnspan=5, sticky="nsew")
        for column in range(5):
            self.niche_area.grid_columnconfigure(column, weight=1, uniform="niche")
        # Altura do maior grupo reservada: a lista não pula de tamanho ao trocar de grupo.
        self.niche_rows = (max(map(len, NICHE_GROUPS.values())) + 5) // 5
        self.niche_buttons = {}
        for key in (None, *NICHES):
            self.niche_buttons[key] = self.studio.button(
                self.niche_area, key or "Todos os nichos", lambda chosen=key: self.pick_niche(chosen),
                style="Selected.Chip.TButton" if key is None else "Item.TButton")
        self.niche_none = self.studio.button(self.niche_area, "", self.pick_first, style="Outline.TButton")
        self.niche_group = next(iter(NICHE_GROUPS))
        self.niche_shown: list = []
        self.niche_text.trace_add("write", lambda *_changed: self.show_niches())
        for row in range(self.niche_rows):
            self.niche_area.grid_rowconfigure(row, minsize=self.niche_none.winfo_reqheight() + px(2))
        self.show_niches()

        def outside(event) -> None:
            path = str(event.widget)
            if panel.winfo_manager() and path != str(self.niche_btn) and not path.startswith(str(panel)):
                panel.place_forget()

        self.studio.window.bind("<Button-1>", outside, add="+")
        self.studio.window.bind("<Escape>", lambda _event: panel.place_forget(), add="+")
        return panel

    def open_group(self, group: str) -> None:
        self.niche_group = group
        if self.niche_text.get():
            self.niche_text.set("")  # já redesenha
        else:
            self.show_niches()

    def show_niches(self) -> None:
        """Mostra os nichos do grupo aberto ou, com algo escrito, os que combinam em qualquer grupo."""
        from reels_discover import NICHE_GROUPS, find_niches
        px, typed = self.studio.px, " ".join(self.niche_text.get().split())
        for button in (*self.niche_buttons.values(), self.niche_none):
            button.grid_forget()
        self.niche_shown = find_niches(typed)[:5 * self.niche_rows] if typed else list(NICHE_GROUPS[self.niche_group])
        for group, button in self.group_buttons.items():
            button.configure(style="Selected.Chip.TButton" if group == self.niche_group and not typed else "Item.TButton")
        for index, name in enumerate(self.niche_shown if typed else [*self.niche_shown, None]):
            row, column = divmod(index, 5)
            self.niche_buttons[name].grid(row=row, column=column, sticky="ew", padx=px(2), pady=px(1))
        if typed and not self.niche_shown:
            self.niche_none.configure(text=f"Buscar vídeos de “{elide(self.studio.list_font, typed, px(200))}”")
            self.niche_none.grid(row=0, column=0, columnspan=5, sticky="ew", padx=px(2))

    def pick_first(self) -> None:
        """Enter: abre o primeiro nicho achado; sem nenhum, procura pelo que foi escrito."""
        typed = " ".join(self.niche_text.get().split())
        if len(typed) < 2:
            return
        if self.niche_shown:
            self.pick_niche(self.niche_shown[0])
            return
        self.niche_list.place_forget()
        self.mark_niche(None)
        self.theme_text.set(typed.replace("/", " "))
        self.search()

    def toggle_niches(self) -> None:
        if self.niche_list.winfo_manager():
            self.niche_list.place_forget()
            return
        from reels_discover import NICHE_GROUPS
        self.open_group(next((group for group, names in NICHE_GROUPS.items() if self.niche in names), self.niche_group))
        page = self.niche_list.master
        x = self.niche_btn.winfo_rootx() - page.winfo_rootx()
        y = self.niche_btn.winfo_rooty() - page.winfo_rooty() + self.niche_btn.winfo_height() + self.studio.px(4)
        # A lista inteira precisa caber, mesmo em janela pequena ou com zoom do Windows.
        self.niche_list.place(x=max(0, min(x, page.winfo_width() - self.niche_list.winfo_reqwidth() - self.studio.px(8))),
                              y=max(0, min(y, page.winfo_height() - self.niche_list.winfo_reqheight() - self.studio.px(8))))
        self.niche_list.lift()

    def pick_niche(self, name: str | None) -> None:
        """Marca o nicho, fecha a lista e já procura."""
        self.niche_list.place_forget()
        self.mark_niche(name)
        if self.niche:
            if "/" in self.theme_text.get():
                self.theme_text.set("")  # o link era de outra busca
            self.search()

    def mark_niche(self, name: str | None) -> None:
        self.niche = name
        for key, button in self.niche_buttons.items():
            button.configure(style="Selected.Chip.TButton" if key == name else "Item.TButton")
        self.name_filter()

    def name_elsewhere(self) -> None:
        """Diz qual assunto os botões das redes vão abrir."""
        typed = self.theme_text.get().strip()
        words = "" if "/" in typed else typed or self.niche or ""
        self.elsewhere.set(f"Ver “{elide(self.studio.list_font, words, self.studio.px(170))}” no" if words else
                           "Ver também no")

    def name_filter(self) -> None:
        order = "Em alta" if self.order.get() == "em alta" else "Mais vistos"
        self.niche_btn.configure(text=f"{order} · {self.niche or 'Todos os nichos'}  ▾",
                                 style="Outline.TButton" if self.niche else "TButton")
        self.name_elsewhere()

    def reorder(self) -> None:
        """Troca a ordem; com algo já escolhido, fecha a lista e procura de novo."""
        self.name_filter()
        if self.niche or len(self.theme_text.get().strip()) > 1:
            self.niche_list.place_forget()
            self.search()

    def fail(self, message: str) -> None:
        self.status_line.configure(fg=theme.ERROR)
        self.status.set(f"⚠ Erro: {message}")

    def browse(self, where: str) -> None:
        import webbrowser
        from reels_discover import NICHES, DiscoverError, browser_links
        try:
            typed = self.theme_text.get()
            words = NICHES[self.niche][0] if self.niche else ""
            address = browser_links(words if "/" in typed else f"{typed} {words}".strip())[where]
        except DiscoverError as error:
            self.fail(str(error))
            self.entry.focus_set()
            return
        self.copied = self.clipboard()  # o que já estava copiado não conta
        self.copy_until = monotonic() + 20 * 60
        self.status_line.configure(fg=theme.TEXT)
        self.status.set(f"Abri a busca no {where}. Copie o link do vídeo que gostar: ele aparece aqui sozinho.")
        webbrowser.open(address)
        if not self.copy_watching:
            self.copy_watching = True
            self.studio.window.after(1000, self.check_copied)

    def clipboard(self) -> str:
        try:
            text = self.studio.window.clipboard_get()
        except tk.TclError:
            return ""
        return text if len(text) < 2000 else ""

    def paste_link(self) -> None:
        """Usa o link, a foto ou o vídeo copiado e já procura parecidos."""
        copied = copied_media(self.studio.root / "Temp")
        if copied is not None:
            self.search(copied)
            return
        from reels_links import LinkReferenceError, link_from_paste
        text = self.clipboard().strip()
        try:
            link = link_from_paste(text)
        except LinkReferenceError as error:
            self.fail(str(error) if "://" in text else "Copie um link, uma foto ou um vídeo e clique em Colar.")
            self.entry.focus_set()
            return
        self.theme_text.set(link)
        self.search()

    def check_copied(self) -> None:
        """Depois de abrir o navegador, recebe só links de vídeo que a pessoa copiar."""
        if monotonic() > self.copy_until:
            self.copy_watching = False
            return
        self.studio.window.after(1000, self.check_copied)
        text = self.clipboard()
        if text == self.copied:
            return
        self.copied = text
        if not re.search(r"(?:tiktok\.com|instagram\.com|pinterest\.|pin\.it)/", text, re.I):
            return
        from reels_links import LinkReferenceError, link_from_paste
        try:
            link = link_from_paste(text)
        except LinkReferenceError:
            return
        if link in self.copied_links:
            return
        self.copied_links.add(link)
        self.status_line.configure(fg=theme.TEXT)
        self.status.set("Recebi o link copiado. Buscando a capa…")
        events, root = self.studio.events, self.studio.root

        def work() -> None:
            import reels_discover
            try:
                events.put(("ideas_link", (link, reels_discover.from_link(root, link))))
            except reels_discover.DiscoverError as error:
                events.put(("ideas_link", (link, str(error))))
            except Exception:
                events.put(("log", traceback.format_exc()))
                events.put(("ideas_link", (link, "Não consegui ler esse link. Copie de novo.")))

        Thread(target=work, daemon=True).start()

    def search(self, video: Path | None = None) -> None:
        import reels_discover
        if video is not None:
            self.mark_niche(None)
            self.theme_text.set("")
        subject, order, root = self.theme_text.get(), self.order.get(), self.studio.root
        niche = self.niche
        if len(subject.strip()) < 2 and not niche and video is None:
            self.fail("Marque um nicho, escreva um tema ou cole o link de um vídeo.")
            self.entry.focus_set()
            return
        from reels_links import LinkReferenceError, link_from_paste
        link = None
        if "/" in subject:
            try:
                link = link_from_paste(subject)
            except LinkReferenceError as error:
                if "://" in subject:
                    self.fail(str(error))
                    self.entry.focus_set()
                    return
        ticket = self.ticket = object()
        events = self.studio.events
        self.show_waiting()
        self.status_line.configure(fg=theme.TEXT)
        self.status.set("Descobrindo o tema… Leva cerca de um minuto." if video else
                        "Lendo o assunto do link… Leva cerca de um minuto." if link else
                        f"Procurando vídeos de {niche if niche else 'seu tema'}… Leva cerca de meio minuto.")
        self.progress.pack(fill="x", pady=(self.studio.px(4), 0))
        self.progress.start(40)

        def work() -> None:
            def report(text) -> None:
                events.put(("ideas_progress", (ticket, str(text))))

            used = None
            try:
                if video is not None:
                    used, found = reels_discover.similar_to_file(root, video, order, report)
                elif link:
                    used, found = reels_discover.similar(root, link, order, report)
                elif niche:
                    found = reels_discover.by_niche(root, niche, subject, order, report)
                else:
                    found = reels_discover.search(root, subject, order, report)
            except reels_discover.DiscoverError as error:
                message = str(error)
                if link and used is None:
                    try:  # sem assunto escrito: ao menos mostra o próprio vídeo para usar como referência
                        events.put(("ideas_alone", (ticket, (message, reels_discover.from_link(root, link)))))
                        return
                    except Exception:
                        events.put(("log", traceback.format_exc()))
                events.put(("ideas_error", (ticket, message)))
            except Exception:
                events.put(("log", traceback.format_exc()))
                events.put(("ideas_error", (ticket, "A busca não funcionou agora. Tente de novo.")))
            else:
                events.put(("ideas_done", (ticket, (used, found))))
            finally:
                if video is not None and video == root / "Temp" / "foto_colada.png":
                    video.unlink(missing_ok=True)

        Thread(target=work, daemon=True).start()

    def event(self, kind: str, value) -> None:
        ticket, data = value
        if kind == "ideas_link":
            if isinstance(data, str):
                self.copied_links.discard(ticket)
                self.fail(data)
                return
            self.show([data] + [item for item in self.items if item.link != data.link])
            self.status_line.configure(fg=theme.TEXT)
            self.status.set(f"Vídeo do {data.service} adicionado. Pode copiar outros.")
            return
        if ticket is not self.ticket:
            return  # resposta de uma busca antiga
        if kind == "ideas_progress":
            self.status.set(data)
            return
        self.progress.stop()
        self.progress.pack_forget()
        if kind == "ideas_error":
            self.clear()
            self.fail(data)
            self.empty.grid()
        elif kind == "ideas_alone":
            message, own = data
            self.show([own])
            self.status.set("Este é o vídeo do link. O texto dele não mostra o assunto: escolha um nicho ou "
                            "escreva o tema para procurar parecidos." if "não tem texto" in message else
                            f"O {own.service} não liberou o assunto deste vídeo agora. Você pode usá-lo como "
                            "referência ou escrever o tema para procurar parecidos.")
            self.theme_text.set("")
        else:
            used, found = data
            if used:
                self.theme_text.set(used)  # a pessoa pode corrigir as palavras e buscar de novo
            self.show(found)
            from reels_discover import NICHES, related_tags
            niche_words = (NICHES[self.niche][0], *NICHES[self.niche][1]) if self.niche else ()
            self.show_related(related_tags(found, " ".join((used or self.theme_text.get(), *niche_words))))
            if used and found:
                self.status.set(f"Achei {len(found)} parecidos · procurei por: {used}")
            elif found and self.niche:
                self.status.set(f"{self.niche} · {len(found)} vídeos "
                                f"{'em alta' if self.order.get() == 'em alta' else 'mais vistos'}")

    def clear(self) -> None:
        self.show_related([])
        for card in self.cards:
            card.destroy()
        self.cards, self.items, self.columns, self.card_width = [], [], 0, 0
        self.scroll.canvas.yview_moveto(0)

    def cover(self, data: bytes | None):
        if not data:
            return None
        from io import BytesIO
        from PIL import Image
        try:
            with Image.open(BytesIO(data)) as opened:
                return opened.convert("RGB")
        except (OSError, ValueError, SyntaxError):
            return None

    def show_waiting(self) -> None:
        """Lugares vazios enquanto a busca não volta."""
        self.clear()
        self.empty.grid_remove()
        self.cards = [self.idea_card(None) for _ in range(6)]
        self.place()

    def idea_card(self, item) -> theme.Card:
        """Cartão de um vídeo; .fit(largura) ajusta capa e textos à coluna."""
        studio, px = self.studio, self.studio.px
        card = theme.Card(self.grid, padx=10, pady=10)
        image = self.cover(item.picture) if item else None
        picture = tk.Label(card.body, bg=theme.CARD, borderwidth=0)
        picture.pack()
        title = studio.label(card.body, bold=True)
        title.configure(height=2, anchor="nw")
        title.pack(fill="x", pady=(px(8), 0))
        about = studio.label(card.body, color=theme.MUTED)
        about.pack(fill="x", pady=(px(2), 0))

        def paint(_event=None) -> None:
            wide = card.inside
            picture.picture = idea_picture(studio.window, image, wide, wide * 5 // 4, item)
            picture.configure(image=picture.picture)

        def fit(width: int) -> None:
            card.inside = width - 2 * px(10)
            if item:
                title.configure(text=clip_lines(studio.title_font, item.title, card.inside))
                about.configure(text=elide(studio.list_font, item.origin, card.inside))
            paint()

        card.fit = fit
        picture.bind("<<ReelsTheme>>", paint)
        if item is None:
            return card
        picture.configure(cursor="hand2")
        picture.bind("<Button-1>", lambda _event: self.watch(item.link))
        theme.tooltip(picture, "Clique para assistir no navegador.")
        studio.button(card.body, "Usar como referência", lambda: studio.use_edit_reference(item.link),
                      style="Outline.TButton").pack(fill="x", pady=(px(8), px(6)))
        studio.button(card.body, "Criar roteiro", lambda: self.script(item.link), style="Compact.TButton").pack(fill="x")
        return card

    def show(self, found: list) -> None:
        self.clear()
        self.empty.grid_remove()
        self.items = list(found)
        for item in self.items:
            self.cards.append(self.idea_card(item))
        self.status.set(f"{len(self.items)} vídeos encontrados.")
        if not self.items:
            self.status.set("Nenhum vídeo encontrado. Tente outras palavras.")
            self.empty.grid()
        self.place()

    def script(self, link: str) -> None:
        self.studio.show_page("reference")
        self.studio.reference(initial_link=link)

    def watch(self, link: str) -> None:
        import webbrowser
        webbrowser.open(link)

    def place(self) -> None:
        if not self.cards:
            return
        gap = self.studio.px(12)
        room = self.scroll.canvas.winfo_width() - self.studio.px(16 + 6) + gap
        columns = max(1, room // self.studio.px(196))
        width = room // columns - gap
        if (columns, width) == (self.columns, self.card_width):
            return
        for column in range(max(columns, self.columns)):
            self.grid.grid_columnconfigure(column, weight=0, minsize=width + gap if column < columns else 0)
        self.columns, self.card_width = columns, width
        for index, card in enumerate(self.cards):
            card.fit(width)
            card.grid(row=index // columns, column=index % columns, sticky="new", padx=(0, gap), pady=(0, gap))


class Studio:
    def __init__(self, window: tk.Tk, root: Path = ROOT):
        self.window, self.root = window, root
        self.parts: list[Path] = []
        self.music: Path | None = None
        self.trims: dict[Path, tuple[float, float | None]] = {}
        self.visual_parts: set[Path] = set()
        self.staged: Path | None = None
        self.result: Path | None = None
        self.events = Queue()
        self.busy = False
        self.updates = self.update_box = None  # só no programa aberto de verdade: ver main
        self.history: list[str] = []
        self.project_title = tk.StringVar()
        self.reference_link = tk.StringVar()
        self.reference_hint = tk.StringVar(value=REFERENCE_LINK_HINT)
        self.mode = tk.StringVar(value="fala")
        self.normalize = tk.BooleanVar(value=True)
        self.reduce_noise = tk.BooleanVar(value=False)
        self.framing = tk.StringVar(value="auto")
        self.highlight = tk.BooleanVar(value=True)
        self.export_quality = tk.StringVar(value="1080p")
        self.save_small, self.save_quality = False, "alta"  # as últimas escolhas de "Como quer salvar?"
        self.match_caption_style = tk.BooleanVar(value=True)
        self.match_look = tk.BooleanVar(master=window, value=True)
        self.review_captions = tk.BooleanVar(master=window, value=True)
        self.review_window: tk.Toplevel | None = None
        self.check_window: tk.Toplevel | None = None
        self.cutter = None
        self.photo_page = None
        self.color_filter = tk.StringVar(master=window, value="Original")
        self.preparing: set = set()
        self.photo_ticket: object | None = None
        self.edit_clock = PausableClock()
        self.opening_caption = ""
        self.caption_options = CaptionOptions()
        self.music_level = tk.StringVar(value="equilibrada")
        self.beat_sync = tk.BooleanVar(value=False)
        self.part_count = tk.StringVar(value="Nenhum arquivo adicionado")
        self.music_label = tk.StringVar(value="Música opcional")
        self.edit_reference: Path | str | None = None
        self.downloaded_reference: Path | None = None
        self.reference_ticket: object | None = None
        self.reference_download_error = False
        self.edit_reference_link = tk.StringVar()
        self.edit_reference_label = tk.StringVar()
        self.status = tk.StringVar(value="Adicione os vídeos para começar.")
        self.progress_stats = tk.StringVar()
        self.edit_progress: ProgressEstimator | None = None
        self.next_progress_refresh = 0.0
        self.details_panel = None
        self.details_text = None
        self.hint = tk.StringVar(value=FOLDER_HINT)
        self.mode_detail = tk.StringVar()
        self.preset: str | None = None
        self.preset_hint = tk.StringVar(value=PRESET_INTRO)
        self.tools = root / "Ferramentas" / "ffmpeg"
        self.thumbnails = Thumbnailer()
        self.part_pictures: list = []
        self.status_is_error = False
        self.stage_state = self.stage_picture = None
        self.compare_pair: tuple[Path, Path] | None = None
        self.pending_reference: Path | None = None
        self.references: dict[Path, Path] = {}
        self.compare_panel = None
        self.temp_folders: list[Path] = []
        self.undo_steps: list = []
        self.sticker_window = None
        self.draft_saved = None
        self.draft_check = 0.0
        self.reference_panel = None
        self.support_panel = None
        theme.set_mode(window, theme.load_preference(root), root)
        theme.window(window, "Reels Studio")
        area_x, area_y, area_w, area_h = theme.work_area(window)
        area_h -= self.px(32)  # barra de título
        width, height = min(self.px(1200), area_w - 16), min(self.px(780), area_h - 8)
        window.geometry(f"{width}x{height}+{area_x + max(0, (area_w - width) // 2 - 8)}+{area_y}")
        window.minsize(min(self.px(920), area_w - 16), min(self.px(600), area_h - 8))
        window.protocol("WM_DELETE_WINDOW", self.close)
        self.list_font = tkfont.Font(root=window, font=theme.BODY)
        self.title_font = tkfont.Font(window, font=theme.BOLD)
        self.draw()
        for name in ("mode", "normalize", "reduce_noise", "framing", "highlight", "match_caption_style",
                     "music_level", "beat_sync"):
            getattr(self, name).trace_add("write", self.forget_preset)
        self.color_filter.trace_add("write", lambda *_args: self.paint_stage())
        try:
            import reels_drop_ole
            import reels_dropped
            from reels_drop import install_drop
            if (reels_drop_ole.install(window, lambda found: reels_dropped.received(self, found))
                    or install_drop(window, lambda names: reels_dropped.arrive(self, names))):
                self.drop_hint.set("Arraste vídeos e fotos aqui. O arquivo de cima entra primeiro.")
        except (ImportError, OSError):
            pass
        self.sync()
        window.bind("<Control-z>", self.undo_key, add="+")
        window.bind("<Control-Z>", self.undo_key, add="+")
        self.default_look()
        if reels_draft.restore(self):
            self.home.build()
        window.after(85, self.poll)

    def px(self, value: float) -> int:
        return theme.px(self.window, value)

    def label(self, parent, text="", *, variable=None, size=10, color=None, bg=None, bold=False, wrap=0):
        return tk.Label(parent, text=text, textvariable=variable, fg=color or theme.TEXT, bg=bg or theme.CARD,
                        font=(theme.FONT, size, "bold" if bold else "normal"), anchor="w",
                        justify="left", wraplength=self.px(wrap) if wrap else 0, borderwidth=0)

    def flow(self, parent, text="", *, variable=None, color=None, bg=None, bold=False):
        """Texto que quebra a linha conforme a largura disponível."""
        label = self.label(parent, text, variable=variable, color=color or theme.MUTED, bg=bg, bold=bold)
        label.configure(width=1)
        return theme.autowrap(label)

    @staticmethod
    def button(parent, text, action, *, style="TButton"):
        return ttk.Button(parent, text=text, command=action, style=style)

    def draw(self) -> None:
        header = tk.Frame(self.window, bg=theme.BG)
        header.pack(fill="x", padx=self.px(20), pady=(self.px(12), self.px(10)))
        export_row = self.export_row = tk.Frame(header, bg=theme.BG)
        export_row.pack(side="right")
        self.logo_label = tk.Label(header, bg=theme.BG, borderwidth=0)
        self.logo_label.pack(side="left", padx=(0, self.px(8)))
        self.logo_label.bind("<<ReelsTheme>>", lambda _event: self.paint_logo())
        self.title_label = self.label(header, "Reels Studio", size=15, bg=theme.BG, bold=True)
        self.title_label.pack(side="left", padx=(0, self.px(16)))
        self.tabs = {}
        for key, (text, _short, _icon) in TABS.items():
            if key == "settings":
                continue
            button = self.button(header, text, lambda page=key: self.show_page(page), style="Tab.TButton")
            button.pack(side="left", padx=(0, self.px(4)))
            self.tabs[key] = button
        self.tabs["settings"] = self.button(export_row, "Configurações", lambda: self.show_page("settings"),
                                            style="Tab.TButton")
        self.tabs["settings"].pack(side="left")
        self.tab_icons = True
        self.header = header
        self.header_width = 0
        header.bind("<Configure>", lambda event: self.fit_header(event.width))
        self.paint_logo()

        tk.Frame(self.window, bg=theme.BORDER, height=1).pack(fill="x")
        workspace = tk.Frame(self.window, bg=theme.BG)
        workspace.pack(fill="both", expand=True)
        workspace.grid_columnconfigure(0, weight=1)
        workspace.grid_rowconfigure(0, weight=1)
        # Sem isto o Tk não mostra de novo a página que pede 1x1 (Criar roteiro) e ela fica vazia.
        workspace.grid_propagate(False)
        self.pages = {key: tk.Frame(workspace, bg=theme.BG) for key in TABS}
        for page in self.pages.values():
            page.grid(row=0, column=0, sticky="nsew")
        self.draw_reference(self.pages["reference"])
        self.draw_editor(self.pages["edit"])
        self.draw_gallery(self.pages["gallery"])
        self.ideas = IdeasPage(self, self.pages["ideas"])
        from reels_settings import SettingsPage
        self.settings = SettingsPage(self, self.pages["settings"], EXPORT_QUALITIES, MUSIC_LEVELS)
        from reels_home import HomePage
        self.home = HomePage(self, self.pages["home"])
        self.show_page("home")

    def open_foco(self) -> None:
        from reels_cut_window import open_recordings
        open_recordings(self)

    def record_screen(self) -> None:
        """Abre o Foco, o gravador de tela instalado junto. O vídeo pronto volta por "--cortar"."""
        from reels_abrir import start
        from reels_cut_window import recorder
        try:
            start("Foco", recorder(self.root), cwd=self.root)
        except OSError:
            messagebox.showinfo("Gravar a tela", "Não consegui abrir o Foco. Abra ele pelo ícone da área de trabalho.",
                                parent=self.window)

    def cut_file(self, path: Path) -> None:
        """Vídeo mandado por outro programa (o Foco): abre direto em Cortar vídeo."""
        if path.is_file() and path.suffix.casefold() in VIDEO_SUFFIXES | {".mkv", ".webm"}:
            self.show_page("cut")
            self.cutter.open_video(path)

    def paint_logo(self) -> None:
        self.logo = theme.logo(self.window, self.px(28))
        self.logo_label.configure(image=self.logo)

    def fit_header(self, width: int) -> None:
        """Em janelas estreitas, somem primeiro os textos que só enfeitam; os controles ficam."""
        if width == self.header_width:
            return  # só a largura importa; refazer por altura entraria em repetição sem fim
        self.header_width = width
        if not self.title_label.winfo_manager():
            self.title_label.pack(after=self.logo_label, side="left", padx=(0, self.px(16)))
        self.export_row.pack_forget()
        self.export_row.pack(side="right", before=self.logo_label)

        def outer(item) -> int:
            """Largura pedida pelo item, contando o espaço em volta dele."""
            info = item.pack_info()
            value = info.get("padx", 0)  # número, par ou texto, conforme o Tk
            gaps = [int(float(part)) for part in str(value).strip("()").replace(",", " ").split()]
            return item.winfo_reqwidth() + (sum(gaps) if len(gaps) > 1 else 2 * sum(gaps))

        def crowded() -> bool:
            self.header.update_idletasks()
            slaves = self.header.pack_slaves()
            row = sum(outer(item) for item in slaves if item.pack_info()["side"] != "bottom")
            inner = 2 * int(str(self.header.cget("padx"))) if "padx" in self.header.keys() else 0
            return row + inner + self.px(8) > width

        def look(short: bool, icons: bool, gear: bool = False) -> None:
            self.tab_icons = icons
            for key, button in self.tabs.items():
                full, small, _icon = TABS[key]
                button.configure(text="" if gear and key == "settings" else small if short else full)
            self.paint_tabs(gear)

        look(False, True)
        if crowded():
            self.title_label.pack_forget()
        # Cada passo só entra se o anterior não couber: primeiro saem os ícones, depois os nomes encurtam.
        for step in ((False, False), (True, False), (True, False, True)):
            if not crowded():
                return
            look(*step)
        if crowded():  # nem assim: nomes inteiros e Configurações na linha de baixo
            look(False, False)
            self.export_row.pack_forget()
            self.export_row.pack(side="bottom", anchor="e", pady=(self.px(8), 0), before=self.logo_label)

    def paint_tabs(self, gear: bool | None = None) -> None:
        """Ícone de cada aba: vermelho na aberta, apagado nas outras."""
        if gear is None:
            gear = not str(self.tabs["settings"].cget("text"))
        for key, button in self.tabs.items():
            chosen = str(button.cget("style")) == "Selected.Tab.TButton"
            alone = gear and key == "settings"
            picture = theme.icon(button, TABS[key][2], "ACCENT_MARK" if chosen else "MUTED", 14, 0 if alone else 5) \
                if self.tab_icons or alone else None
            button.configure(image=picture or "", compound="image" if alone else "left")
            if alone and picture is None:
                button.configure(text="⚙", compound="none")

    def toggle_theme(self) -> None:
        mode = "claro" if theme.MODE == "escuro" else "escuro"
        theme.set_mode(self.window, mode, self.root)
        theme.save_preference(self.root, mode)
        self.status_line.configure(fg=theme.ERROR if self.status_is_error else theme.TEXT)
        icon = theme.icon_path(self.root)
        if icon is not None:
            theme.update_shortcut_async(icon, APP_DIR / "reels_app.pyw")

    def show_page(self, key: str) -> None:
        was_cutting = bool(self.pages["cut"].winfo_manager())
        if key == "cut" and self.cutter is None:
            self.cutter = self.open_editor("cut")
            if self.cutter is None:
                return
        was_photo = bool(self.pages["photo"].winfo_manager())
        if key == "photo" and self.photo_page is None:
            self.photo_page = self.open_editor("photo")
            if self.photo_page is None:
                return
        for name, page in self.pages.items():
            if name == key:
                page.grid()
            else:
                page.grid_remove()
            self.tabs[name].configure(style="Selected.Tab.TButton" if name == key else "Tab.TButton")
        self.paint_tabs()
        if key == "home":
            self.home.refresh()
        if key == "gallery":
            self.refresh_gallery()
        if key == "settings":
            self.settings.refresh()
        if self.cutter is not None and was_cutting != (key == "cut"):
            self.cutter.shown() if key == "cut" else self.cutter.hidden()
        if self.photo_page is not None and was_photo != (key == "photo"):
            self.photo_page.shown() if key == "photo" else self.photo_page.hidden()

    def open_editor(self, key: str):
        """Monta o editor no primeiro uso. Se falhar (o programa foi trocado enquanto estava aberto), avisa e fica onde está."""
        try:
            if key == "cut":
                from reels_cut_window import CutPage as Page
            else:
                from reels_photo_window import PhotoPage as Page
            return Page(self, self.pages[key])
        except Exception:
            import traceback
            traceback.print_exc()
            for child in self.pages[key].winfo_children():
                child.destroy()
            messagebox.showwarning("Reels Studio", "Não consegui abrir esta parte. O programa pode ter sido atualizado "
                                   "enquanto estava aberto.\n\nFeche e abra o Reels Studio. A sua edição fica guardada.",
                                   parent=self.window)
            return None

    def draw_reference(self, page: tk.Frame) -> None:
        from reels_reference import bind_reference_paste

        scroll = theme.ScrollPage(page)
        scroll.pack(fill="both", expand=True)
        column = tk.Frame(scroll.inner, bg=theme.BG)
        column.pack(fill="x", padx=self.px(16), pady=(self.px(14), self.px(16)))
        top = tk.Frame(column, bg=theme.BG)
        top.pack(fill="x", pady=(0, self.px(10)))
        self.label(top, "Criar roteiro", size=16, bg=theme.BG, bold=True).pack(side="left")
        self.label(top, "Use um vídeo como inspiração e receba as instruções cena por cena.", color=theme.MUTED,
                   bg=theme.BG).pack(side="left", padx=(self.px(12), 0), pady=(self.px(6), 0))
        card = theme.Card(column, padx=18, pady=16)
        card.pack(fill="x")
        content = card.body
        link_header = tk.Frame(content, bg=theme.CARD)
        link_header.pack(fill="x", pady=(0, self.px(6)))
        self.label(link_header, "Cole o link do vídeo", bold=True).pack(side="left")
        line = tk.Frame(content, bg=theme.CARD)
        line.pack(fill="x")
        generate = self.button(line, "Gerar roteiro", self.reference_from_link, style="Primary.TButton")
        generate.pack(side="right", padx=(self.px(10), 0))
        self.reference_entry = ttk.Entry(line, textvariable=self.reference_link, font=(theme.FONT, 11))
        self.reference_entry.pack(side="left", fill="x", expand=True)
        paste = bind_reference_paste(self.reference_entry, self.reference_link, self.reference_from_link,
                                     self.reference_hint.set)
        self.button(link_header, "Colar link", paste, style="Ghost.TButton").pack(side="right")
        self.reference_entry.bind("<Return>", lambda _event: self.reference_from_link())
        self.flow(content, variable=self.reference_hint).pack(fill="x", pady=(self.px(8), self.px(18)))
        tk.Frame(content, bg=theme.BORDER, height=1).pack(fill="x", pady=(0, self.px(18)))
        file_row = tk.Frame(content, bg=theme.CARD)
        file_row.pack(fill="x")
        self.button(file_row, "Escolher vídeo salvo", self.choose_reference_video).pack(side="left")
        self.label(file_row, "MP4 ou MOV do iPhone", color=theme.MUTED).pack(side="left", padx=(self.px(12), 0))

        steps = tk.Frame(column, bg=theme.BG)
        steps.pack(fill="x", pady=(self.px(14), 0))
        for index, (title, detail) in enumerate((
            ("Onde colocar o celular", "O roteiro mostra a posição da câmera em cada cena."),
            ("O que gravar", "Você vê o que fazer ou falar, cena por cena."),
            ("Quanto tempo", "Cada cena tem a duração certa para o corte."),
        )):
            steps.grid_columnconfigure(index, weight=1, uniform="step")
            tile = theme.Card(steps, padx=14, pady=12)
            tile.grid(row=0, column=index, sticky="nsew", padx=(0 if index == 0 else self.px(10), 0))
            self.flow(tile.body, title, color=theme.TEXT, bold=True).pack(fill="x")
            self.flow(tile.body, detail).pack(fill="x", pady=(self.px(2), 0))

    def reload_filters(self) -> None:
        """A lista muda com o app aberto: a pessoa cria e apaga filtros na tela de foto."""
        self.filter_box.configure(values=tuple(FILTERS), height=min(20, len(FILTERS)))
        if self.color_filter.get() not in FILTERS:
            self.color_filter.set("Original")

    def choose_post(self) -> None:
        """Guarda onde a pessoa vai postar: vale no próximo vídeo e na próxima vez que abrir."""
        try:
            reels_prefs.put(self.root, "formato", self.post_choice.get())
        except (OSError, ValueError):
            self.history.append(traceback.format_exc())
        self.show_post_size()
        self.stage_state = None
        self.paint_stage()

    def show_post_size(self) -> None:
        width, height = reels_post_fit.size(self.post_choice.get(), self.export_quality.get())
        if self.save_small and self.export_quality.get() != "4k":
            width, height = reels_export.smaller(width, height)
        extra = "" if width * 16 == height * 9 else " · fundo borrado em volta"
        self.post_size.set(f"Vai sair em {width} × {height}{extra}")

    def draw_editor(self, page: tk.Frame) -> None:
        from reels_reference import bind_reference_paste

        side, gap = self.px(16), self.px(8)
        footer = tk.Frame(page, bg=theme.BG)
        footer.pack(side="bottom", fill="x")
        tk.Frame(footer, bg=theme.BORDER, height=1).pack(fill="x")
        base = tk.Frame(footer, bg=theme.BG)
        base.pack(fill="x", padx=side, pady=(gap, self.px(12)))
        status_row = tk.Frame(base, bg=theme.BG)
        status_row.pack(fill="x")
        self.error_badge = self.label(status_row, "⚠ Erro:", color=theme.ERROR, bg=theme.BG, bold=True)
        self.progress_line = self.label(status_row, variable=self.progress_stats, color=theme.MUTED, bg=theme.BG)
        self.status_line = self.flow(status_row, variable=self.status, color=theme.TEXT, bg=theme.BG, bold=True)
        self.status_line.pack(side="left", fill="x", expand=True)
        # Lugar fixo da barra: mostrá-la não muda a altura da tela, que assim não é redesenhada inteira.
        self.progress_slot = tk.Frame(base, bg=theme.BG, height=self.px(14))
        self.progress_slot.pack(fill="x")
        self.progress_slot.pack_propagate(False)
        self.progress = ttk.Progressbar(base, mode="determinate", style="Horizontal.TProgressbar")
        self.button_line = button_line = tk.Frame(base, bg=theme.BG)
        button_line.pack(fill="x")
        where = tk.Frame(button_line, bg=theme.BG)
        where.pack(side="left", padx=(0, gap))
        self.label(where, "Onde vai postar", bg=theme.BG, bold=True).grid(row=0, column=0, sticky="w",
                                                                          padx=(0, self.px(8)))
        self.post_choice = tk.StringVar(master=self.window, value=reels_post_fit.chosen(self.root))
        self.post_size = tk.StringVar(master=self.window)
        self.post_box = ttk.Combobox(where, textvariable=self.post_choice, values=reels_formats.titles("v"),
                                     state="readonly", width=22, height=14, font=theme.BODY)
        self.post_box.grid(row=0, column=1, sticky="w")
        self.post_box.bind("<<ComboboxSelected>>", lambda _event: (self.post_box.selection_clear(), self.choose_post()))
        self.label(where, variable=self.post_size, color=theme.MUTED, bg=theme.BG).grid(row=1, column=1, sticky="w")
        self.export_quality.trace_add("write", lambda *_args: self.show_post_size())
        self.show_post_size()
        self.caption_btn = self.button(button_line, "Texto da legenda", self.opening_caption_text, style="Bg.Ghost.TButton")
        self.caption_btn.pack(side="left")
        theme.tooltip(self.caption_btn, "Escreva o texto de abertura em vez de copiar o da referência.")
        self.edit_btn = self.button(button_line, "3. Criar meu Reel", self.ask_start, style="Bg.Primary.TButton")
        self.edit_btn.pack(side="right")
        theme.iconed(self.edit_btn, "check", "ON_ACCENT")
        self.play_btn = self.button(button_line, "Ver vídeo pronto", lambda: self.video_preview(self.result),
                                    style="Bg.TButton")
        self.play_btn.pack(side="right", padx=(0, gap))
        self.compare_btn = self.button(button_line, "Comparar com a referência", self.compare_last,
                                       style="Bg.Outline.TButton")

        scroll = self.edit_scroll = theme.ScrollPage(page)
        scroll.pack(fill="both", expand=True)
        scroll.canvas.bind("<Configure>", lambda _event: self.window.after_idle(self.place_finished), add="+")
        body = tk.Frame(scroll.inner, bg=theme.BG)
        body.pack(fill="both", expand=True, padx=side, pady=side)
        for column, (weight, width) in enumerate(((10, 260), (8, 208), (11, 300))):
            body.grid_columnconfigure(column, weight=weight, minsize=self.px(width), uniform="zones")
        body.grid_rowconfigure(0, weight=1)
        cards = [theme.Card(body, padx=12, pady=12) for _ in range(3)]
        for column, card in enumerate(cards):
            card.grid(row=0, column=column, sticky="nsew", padx=(0 if column == 0 else self.px(12), 0))
        left, centre, right = (card.body for card in cards)

        # Zona 1: mídias
        head = tk.Frame(left, bg=theme.CARD)
        head.pack(fill="x")
        self.label(head, "1. Suas mídias", size=12, bold=True).pack(side="left")
        self.label(head, variable=self.part_count, color=theme.MUTED).pack(side="right")
        self.undo_btn = self.button(head, "Desfazer", lambda: reels_draft.undo(self), style="Compact.TButton")
        theme.tooltip(self.undo_btn, "Traz de volta o que você tirou ou mudou de lugar (Ctrl+Z).")
        add_row = tk.Frame(left, bg=theme.CARD)
        add_row.pack(fill="x", pady=(gap, 0))
        self.foco_btn = self.button(add_row, "Tela gravada", self.open_foco, style="Compact.TButton")
        self.foco_btn.pack(side="right", padx=(gap, 0))
        self.add_btn = self.button(add_row, "Adicionar arquivos", self.add, style="Compact.TButton")
        self.add_btn.pack(side="left", fill="x", expand=True)
        theme.tooltip(self.foco_btn, "Gravar a tela ou usar uma gravação que você já fez.")
        theme.iconed(self.add_btn, "add", "ACCENT_MARK")
        link_row = tk.Frame(left, bg=theme.CARD)
        link_row.pack(fill="x", pady=(gap, 0))
        self.photo_link_btn = self.button(link_row, "Colar link", self.paste_photo_link, style="Compact.TButton")
        self.photo_link_btn.pack(side="right", padx=(gap, 0))
        self.photo_link = tk.StringVar(master=self.window)
        self.photo_link_entry = ttk.Entry(link_row, textvariable=self.photo_link, font=theme.BODY, width=8)
        self.photo_link_entry.pack(side="left", fill="x", expand=True)
        self.photo_link_entry.bind("<<Paste>>", lambda _event: (self.paste_photo_link(), "break")[1])
        self.photo_link_entry.bind("<Return>", lambda _event: self.add_photo_link(self.photo_link.get()))
        theme.tooltip(self.photo_link_entry, "Link de foto do Instagram ou do Pinterest. A foto entra na lista abaixo.")
        hint = tk.Label(self.photo_link_entry, text="Cole o link de uma foto", bg=theme.INPUT, fg=theme.MUTED,
                        font=theme.BODY, borderwidth=0)
        hint.bind("<Button-1>", lambda _event: self.photo_link_entry.focus_set())

        def show_hint(*_changed) -> None:
            if self.photo_link.get():
                hint.place_forget()
            else:
                hint.place(x=self.px(10), rely=.5, anchor="w")

        self.photo_link.trace_add("write", show_hint)
        show_hint()
        extra = tk.Frame(left, bg=theme.CARD)
        extra.pack(fill="x", pady=(gap, gap))
        extra.grid_columnconfigure(0, weight=1, uniform="extra")
        extra.grid_columnconfigure(1, weight=1, uniform="extra")
        self.resume_btn = self.button(extra, "Retomar edição", self.resume, style="Ghost.TButton")
        self.resume_btn.grid(row=0, column=0, sticky="ew")
        self.support_btn = self.button(extra, "Cenas de apoio", self.edit_support, style="Ghost.TButton")
        self.support_btn.grid(row=0, column=1, sticky="ew", padx=(gap, 0))
        order = tk.Frame(left, bg=theme.CARD)
        order.pack(side="bottom", fill="x", pady=(gap, 0))
        for column in range(3):
            order.grid_columnconfigure(column, weight=1, uniform="order")
        self.up_btn = self.button(order, "Subir", lambda: self.move(-1), style="Compact.TButton")
        self.down_btn = self.button(order, "Descer", lambda: self.move(1), style="Compact.TButton")
        self.remove_btn = self.button(order, "Remover", self.remove, style="Compact.TButton")
        for column, button in enumerate((self.up_btn, self.down_btn, self.remove_btn)):
            button.grid(row=0, column=column, sticky="ew", padx=(0 if column == 0 else gap, 0))
            theme.iconed(button, ("up", "down", "delete")[column], size=12)
        list_frame = tk.Frame(left, bg=theme.INPUT, highlightthickness=1, highlightbackground=theme.BORDER)
        list_frame.pack(fill="both", expand=True)
        self.tree = tree = ttk.Treeview(list_frame, style="Parts.Treeview", show="tree", height=2,
                                        selectmode="browse")
        tree.column("#0", width=self.px(200), minwidth=self.px(120), stretch=True)
        scrollbar = ttk.Scrollbar(list_frame, command=tree.yview)
        scrollbar.pack(side="right", fill="y")
        tree.pack(side="left", fill="both", expand=True, padx=1, pady=1)
        tree.configure(yscrollcommand=theme.autoscroll(scrollbar, tree))
        self.drop_hint = tk.StringVar(master=self.window, value="Vídeos MP4/MOV e fotos, incluindo HEIC do iPhone.")
        self.empty_list = tk.Frame(list_frame, bg=theme.INPUT)
        mark = self.label(self.empty_list, "＋", size=22, color=theme.MUTED, bg=theme.INPUT)
        picture = theme.icon(mark, "picture", "MUTED", 30)
        if picture is not None:
            mark.configure(image=picture)
        mark.pack(pady=(0, self.px(6)))
        self.label(self.empty_list, "Nenhum arquivo ainda", bg=theme.INPUT, bold=True).pack()
        hint = self.flow(self.empty_list, variable=self.drop_hint, bg=theme.INPUT)
        hint.configure(anchor="center", justify="center")
        hint.pack(fill="x")
        self.place_empty()
        tree.bind("<<TreeviewSelect>>", lambda _event: self.sync())
        tree.bind("<Double-1>", lambda event: self.preview() if tree.identify_row(event.y) else None)
        tree.bind("<Return>", lambda _event: self.preview())
        tree.bind("<Delete>", lambda _event: self.remove_btn.invoke())
        tree.bind("<Control-Up>", lambda _event: (self.up_btn.invoke(), "break")[1])
        tree.bind("<Control-Down>", lambda _event: (self.down_btn.invoke(), "break")[1])
        tree.bind("<Configure>", lambda _event: self.name_parts())
        tree.bind("<<ReelsTheme>>", lambda _event: self.name_parts())
        theme.tooltip(tree, "Setas escolhem. Ctrl + setas mudam a ordem. Delete remove. O de cima entra primeiro.")

        # Zona 2: prévia da parte escolhida
        self.label(centre, "Prévia", size=12, bold=True).pack(anchor="w")
        self.preview_row = tk.Frame(centre, bg=theme.CARD)
        self.preview_row.pack(side="bottom", fill="x", pady=(gap, 0))
        self.preview_btn = self.button(self.preview_row, "Ver e cortar", self.preview, style="Compact.TButton")
        self.preview_btn.pack(side="left", fill="x", expand=True)
        self.tune_btn = self.button(self.preview_row, "Mais ajustes", self.tune, style="Compact.TButton")
        self.stage_detail = tk.StringVar(master=self.window)
        self.stage_name = tk.StringVar(master=self.window)
        self.name_labels = (self.label(centre, variable=self.stage_detail, color=theme.MUTED),
                            self.label(centre, variable=self.stage_name, bold=True))
        for label in self.name_labels:
            label.pack(side="bottom", fill="x")
        holder = tk.Frame(centre, bg=theme.CARD, width=1, height=self.px(160))
        holder.pack(fill="both", expand=True, pady=gap)
        holder.pack_propagate(False)
        self.stage_holder = holder
        self.check_btn = self.button(centre, "Conferir antes de postar",
                                     lambda: self.open_postcheck(self.result), style="Ghost.TButton")
        self.post_btn = self.button(centre, "Preparar para postar",
                                    lambda: self.post_menu(self.post_btn, self.result), style="Compact.TButton")
        self.compare_video_btn = self.button(centre, "Antes e depois",
                                             lambda: reels_before_after.show(self, self.result), style="Compact.TButton")
        self.sticker_btn = self.button(self.preview_row, "Figurinhas", lambda: self.open_stickers(self.result),
                                       style="Compact.TButton")
        self.live = LiveView(self, centre)
        self.stage = tk.Label(holder, bg=theme.CARD, fg=theme.MUTED, font=theme.BODY, borderwidth=0,
                              compound="center", justify="center")
        self.stage.place(relx=.5, rely=.5, anchor="center")
        self.stage.bind("<Double-1>", lambda _event: self.preview())
        self.stage.bind("<<ReelsTheme>>", lambda _event: self.paint_stage())
        holder.bind("<Configure>", lambda _event: self.paint_stage())

        # Zona 3: ajustes, em grupos
        self.groups = []

        def group(title, first=False):
            row = tk.Frame(right, bg=theme.CARD)
            row.pack(fill="x", pady=(0 if first else self.px(12), self.px(4)))
            if not first:
                self.groups.append(row)
            self.label(row, title, bold=True).pack(side="left")
            return row

        def pair(*weights):
            row = tk.Frame(right, bg=theme.CARD)
            row.pack(fill="x", pady=(self.px(4), 0))
            for column, weight in enumerate(weights):
                row.grid_columnconfigure(column, weight=weight)
            return row

        title = group("2. Referência e estilo", first=True)
        self.label(title, variable=self.edit_reference_label, color=theme.MUTED).pack(side="right")
        self.edit_reference_entry = ttk.Entry(right, textvariable=self.edit_reference_link, font=theme.BODY, width=10)
        self.edit_reference_entry.pack(fill="x")
        paste = bind_reference_paste(self.edit_reference_entry, self.edit_reference_link,
                                     self.accept_edit_reference_link,
                                     lambda message: self.show_status(message, error=True))
        self.edit_reference_entry.bind("<Return>", lambda _event: self.accept_edit_reference_link())
        theme.tooltip(self.add_btn, lambda: self.hint.get())
        theme.tooltip(self.edit_reference_entry,
                      "Cole o link do vídeo (Instagram, TikTok, YouTube, Facebook, Pinterest ou X) para o seu seguir o mesmo formato.")
        row = pair(1, 1, 0)
        self.edit_reference_link_btn = self.button(row, "Colar link", paste, style="Compact.TButton")
        self.edit_reference_link_btn.grid(row=0, column=0, sticky="ew")
        self.edit_reference_file_btn = self.button(row, "Escolher arquivo", self.choose_edit_reference,
                                                    style="Compact.TButton")
        self.edit_reference_file_btn.grid(row=0, column=1, sticky="ew", padx=(gap, 0))
        self.edit_reference_clear_btn = self.button(row, "Tirar", lambda: self.use_edit_reference(None),
                                                     style="Compact.TButton")
        self.edit_reference_clear_btn.grid(row=0, column=2, sticky="ew", padx=(gap, 0))

        group("Estilo pronto")
        chips = tk.Frame(right, bg=theme.CARD)
        chips.pack(fill="x")
        chips.grid_columnconfigure(0, weight=1, uniform="chips")
        chips.grid_columnconfigure(1, weight=1, uniform="chips")
        self.preset_buttons = {}
        for index, (key, (name, detail, _options)) in enumerate(PRESETS.items()):
            button = self.button(chips, name, lambda chosen=key: self.apply_preset(chosen), style="Chip.TButton")
            button.grid(row=index // 2, column=index % 2, sticky="ew",
                        padx=(0 if index % 2 == 0 else gap, 0), pady=(0 if index < 2 else gap, 0))
            theme.tooltip(button, detail)
            self.preset_buttons[key] = button
        preset_note = self.flow(right, variable=self.preset_hint)
        preset_note.pack(fill="x", pady=(self.px(4), 0))

        group("Tipo de vídeo")
        tiles = tk.Frame(right, bg=theme.CARD)
        tiles.pack(fill="x")
        self.mode_buttons = []
        for column, (value, name) in enumerate((("fala", "Com fala"), ("visual", "Sem fala"))):
            tiles.grid_columnconfigure(column, weight=1, uniform="mode")
            radio = ttk.Radiobutton(tiles, text=name, value=value, variable=self.mode, command=self.sync,
                                    style="Tile.TRadiobutton")
            radio.grid(row=0, column=column, sticky="ew", padx=(0 if column == 0 else gap, 0))
            theme.tooltip(radio, "Corta pausas e cria legendas." if value == "fala" else
                          "Junta as cenas com música opcional.")
            self.mode_buttons.append(radio)

        row = group("Filtro de cor")
        self.filter_box = ttk.Combobox(row, state="readonly", textvariable=self.color_filter, values=tuple(FILTERS),
                                       width=12, font=theme.BODY, height=min(20, len(FILTERS)),
                                       postcommand=self.reload_filters)
        self.filter_box.pack(side="right")
        self.filter_box.bind("<<ComboboxSelected>>", lambda _event: self.filter_box.selection_clear())
        theme.tooltip(self.filter_box, "Muda a cor dos vídeos e fotos. A legenda não muda.")
        row = tk.Frame(right, bg=theme.CARD)
        row.pack(fill="x", pady=(self.px(4), 0))
        self.label(row, "Transição", bold=True).pack(side="left")
        self.transition = tk.StringVar(master=self.window, value="Automática")
        self.transition_box = ttk.Combobox(row, state="readonly", textvariable=self.transition,
                                           values=tuple(TRANSITION_CHOICES), width=12, font=theme.BODY)
        self.transition_box.pack(side="right")
        self.transition_box.bind("<<ComboboxSelected>>", lambda _event: self.transition_box.selection_clear())
        theme.tooltip(self.transition_box, "Como passa de um arquivo para o outro. "
                      "Automática só suaviza as trocas muito bruscas.")

        group("Música")
        row = music_row = pair(1, 0, 0)
        self.music_btn = self.button(row, "Adicionar música", self.choose_music, style="Compact.TButton")
        self.music_btn.grid(row=0, column=0, sticky="ew")
        self.clear_music_btn = self.button(row, "Tirar", self.clear_music, style="Ghost.TButton")
        self.clear_music_btn.grid(row=0, column=2, sticky="ew", padx=(gap, 0))
        self.voice_btn = self.button(row, "Separar voz", lambda: self.music is not None and self.separate_track(self.music),
                                     style="Ghost.TButton")
        self.voice_btn.grid(row=0, column=1, sticky="ew", padx=(gap, 0))
        theme.tooltip(self.voice_btn, "Separa a música e a voz da trilha escolhida em dois arquivos.")
        music_note = self.flow(right, variable=self.music_label)
        music_note.pack(fill="x", pady=(self.px(4), 0))

        group("Nome do vídeo (opcional)")
        self.title_entry = ttk.Entry(right, textvariable=self.project_title, font=theme.BODY, width=10)
        self.title_entry.pack(fill="x")
        theme.tooltip(self.music_btn, lambda: self.music_label.get())
        theme.iconed(self.music_btn, "music", size=13)
        self.compact = False
        self.body_height = 0
        notes = ((preset_note, chips), (music_note, music_row))

        def density(event) -> None:
            """Em janelas baixas, os textos de apoio saem e os grupos se aproximam."""
            tall = self.body_height >= self.px(470)
            self.body_height = event.height
            if self.live.active and tall != (event.height >= self.px(470)):
                self.live.paint()
            compact = event.height < self.px(580)
            if compact == self.compact:
                return
            self.compact = compact
            for row in self.groups:
                row.pack_configure(pady=(self.px(4 if compact else 12), self.px(2 if compact else 4)))
            for note, before in notes:
                if compact:
                    note.pack_forget()
                else:
                    note.pack(fill="x", pady=(self.px(4), 0), after=before)

        scroll.canvas.bind("<Configure>", density, add="+")

    def place_empty(self) -> None:
        self.empty_list.place(relx=.5, rely=.5, anchor="center", relwidth=.86)

    def paint_stage(self) -> None:
        """Quadro 9:16 da parte escolhida, no maior tamanho que couber."""
        width, height = self.stage_holder.winfo_width(), self.stage_holder.winfo_height()
        if width < 20 or height < 20:
            width, height = self.px(170), self.px(300)
        height = min(height, width * 16 // 9)
        width = height * 9 // 16
        live = self.live if self.live.active else None
        self.show_live(live is not None)
        index = self.selected()
        part = self.parts[index] if index is not None and index < len(self.parts) else None
        finished = None
        if live is not None:
            part = live.current_part()
        elif not self.parts and not self.busy and self.result is not None and self.result.is_file():
            finished = part = self.result
        image = duration = None
        if part is not None:
            found = self.thumbnails.get(part, self.tools)
            image, duration = found if found else (None, None)
        if live is not None:
            live.describe()
            if live.picture is not None:
                image = live.picture
        state = (str(part), id(image), width, height, theme.MODE, self.trims.get(part), self.stage_name.get(),
                 live is not None and live.index, finished is not None, self.color_filter.get(), self.post_choice.get())
        photo = part is not None and part.suffix.casefold() in PHOTO_SUFFIXES
        if part is None:
            self.stage_name.set("")
            self.stage_detail.set("")
        else:
            font = self.list_font
            self.stage_name.set(elide(font, part.name, max(self.px(120), self.stage_holder.winfo_width() - self.px(32))))
            if finished is not None:
                self.stage_detail.set(f"Pronto · {clock(duration)}" if duration else "Pronto")
            elif photo:
                self.stage_detail.set("Foto")
            else:
                trim = self.trims.get(part)
                used = (f"{mark_text(trim[0])} – {mark_text(trim[1]) if trim[1] is not None else 'fim'}"
                        if trim else "vídeo inteiro")
                self.stage_detail.set(f"{clock(duration)} · {used}" if duration else used.capitalize())
        if state == self.stage_state:
            return
        self.stage_state = state
        if live is not None and live.picture is not None:
            # O quadro ao vivo aparece inteiro, sem cortar as bordas.
            fitted = live.picture.copy()
            fitted.thumbnail((max(2, width), max(2, height)))
            width, height, image = fitted.width, fitted.height, fitted
        zone = reels_post_fit.ZONES.get(self.post_choice.get()) if part is not None and finished is None else None
        if finished is not None and image is not None:  # o pronto pode não ser em pé: aparece inteiro
            fitted = image.copy()
            fitted.thumbnail((max(2, width), max(2, height)))
            width, height, image = fitted.width, fitted.height, fitted
        if live is None and finished is None:  # os quadros ao vivo e o vídeo pronto já vêm com o filtro
            image = tinted(image, self.color_filter.get())
        self.stage_picture = thumbnail_picture(self.window, image, max(2, width), max(2, height), video=not photo,
                                               plain=part is None, zone=zone)
        self.stage.configure(image=self.stage_picture,
                             text="Escolha um arquivo\npara ver aqui" if part is None else "")

    def show_live(self, active: bool) -> None:
        """Durante a edição, o nome e o botão dão lugar à lista de etapas."""
        shown = bool(self.live.panel.winfo_manager())
        if active == shown:
            return
        if active:
            for widget in (self.preview_row, *self.name_labels):
                widget.pack_forget()
            self.live.panel.pack(side="bottom", fill="x", before=self.stage_holder)
        else:
            self.live.panel.pack_forget()
            self.preview_row.pack(side="bottom", fill="x", pady=(self.px(8), 0), before=self.stage_holder)
            for label in self.name_labels:
                label.pack(side="bottom", fill="x", before=self.stage_holder)

    def place_finished(self) -> None:
        """Vídeo pronto em tela baixa: os botões dele sobem para cima da prévia, para não precisar rolar."""
        if self.live.panel.winfo_manager() or not self.preview_row.winfo_manager():
            return
        finished = not self.parts and not self.busy and self.result is not None and self.result.is_file()
        self.window.update_idletasks()
        scroll = self.edit_scroll
        side = "top" if finished and scroll.inner.winfo_reqheight() > scroll.canvas.winfo_height() > 1 else "bottom"
        if str(self.preview_row.pack_info()["side"]) == side:
            return
        rows = [self.preview_row, self.post_btn, self.compare_video_btn, self.check_btn]
        for row in rows:
            row.pack_forget()
        gap = self.px(4)
        if side == "top":
            for row in rows:
                row.pack(side="top", fill="x", pady=(0, gap), before=self.stage_holder)
        else:  # embaixo, o primeiro encaixado fica mais embaixo
            for row in reversed(rows) if finished else rows[:1]:
                row.pack(side="bottom", fill="x", pady=(self.px(8) if row is self.preview_row else gap, 0),
                         before=self.stage_holder)
            for label in self.name_labels:
                label.pack_forget()
                label.pack(side="bottom", fill="x", before=self.stage_holder)

    def apply_preset(self, key: str) -> None:
        if self.busy:
            return
        options = PRESETS[key][2]
        self.show_page("edit")
        self.preset = None
        for name, value in options.items():
            getattr(self, name).set(value)
        self.sync()
        missing = []
        photos = sum(part.suffix.casefold() in PHOTO_SUFFIXES for part in self.parts)
        if key in ("referencia", "reacao") and self.edit_reference is None:
            missing.append("cole o link ou escolha o arquivo da referência")
            self.edit_reference_entry.focus_set()
        if key == "falando":
            if not self.parts:
                missing.append("adicione o vídeo em que você fala")
            elif self.mode.get() != "fala":
                missing.append("adicione um vídeo com fala (só fotos ficam como Sem fala)")
        if key == "fotos":
            if not photos:
                missing.append("adicione as fotos")
            if self.music is None:
                missing.append("escolha a música em Adicionar música")
        if key == "reacao":
            if len(self.parts) != 1 or photos != 1:
                missing.append("deixe só uma foto na lista")
            if self.music is not None:
                missing.append("tire a música no botão Tirar")
        self.preset_hint.set(f"Falta: {'; '.join(missing)}." if missing else "Ajustes aplicados.")
        if missing:
            self.show_status(f"Para o atalho funcionar, falta: {'; '.join(missing)}.")
        self.preset = key
        self.preset_buttons_paint()

    def preset_buttons_paint(self) -> None:
        for key, button in self.preset_buttons.items():
            button.configure(style="Selected.Chip.TButton" if key == self.preset else "Chip.TButton")

    def forget_preset(self, *_args) -> None:
        """Uma opção mudou à mão: o atalho deixa de aparecer marcado."""
        if self.preset is not None and any(getattr(self, name).get() != value
                                           for name, value in PRESETS[self.preset][2].items()):
            self.preset = None
            self.preset_hint.set(PRESET_INTRO)
            self.preset_buttons_paint()

    @staticmethod
    def enabled(widget, value) -> None:
        widget.configure(state="normal" if value else "disabled")

    def selected(self) -> int | None:
        selection = self.tree.selection()
        return self.tree.index(selection[0]) if selection else None

    def sync(self) -> None:
        index = self.selected()
        editable = not self.busy and self.staged is None
        self.enabled(self.add_btn, not self.busy)
        self.enabled(self.photo_link_btn, not self.busy and self.photo_ticket is None)
        self.enabled(self.resume_btn, not self.busy)
        self.enabled(self.support_btn, editable)
        self.enabled(self.up_btn, editable and index is not None and index > 0)
        self.enabled(self.down_btn, editable and index is not None and index + 1 < len(self.parts))
        self.enabled(self.remove_btn, editable and index is not None)
        has_selection = index is not None and index < len(self.parts)
        is_photo = has_selection and self.parts[index].suffix.casefold() in PHOTO_SUFFIXES
        finished = not self.parts and not self.busy and self.result is not None and self.result.is_file()
        self.preview_btn.configure(text="Assistir" if finished else
                                   "Ver foto" if is_photo else "Ver e cortar")
        self.enabled(self.preview_btn, has_selection or finished)
        if has_selection:
            self.tune_btn.configure(text="Editar foto" if is_photo else "Mais ajustes")
            self.tune_btn.pack(side="left", fill="x", expand=True, padx=(self.px(6), 0))
        else:
            self.tune_btn.pack_forget()
        self.enabled(self.tune_btn, has_selection and editable)
        self.filter_box.configure(state="disabled" if self.busy else "readonly")
        self.transition_box.configure(state="disabled" if self.busy else "readonly")
        if self.undo_steps and editable:
            self.undo_btn.pack(side="right", padx=(0, self.px(8)))
        else:
            self.undo_btn.pack_forget()
        self.show_live(self.live.active)  # devolve o botão da prévia antes de encaixar o outro abaixo dele
        if finished and not self.check_btn.winfo_manager():
            self.check_btn.pack(side="bottom", fill="x", pady=(self.px(4), 0), before=self.preview_row)
        elif not finished:
            self.check_btn.pack_forget()
        if finished:
            self.sticker_btn.pack(side="right", padx=(self.px(6), 0), before=self.preview_btn)
        else:
            self.sticker_btn.pack_forget()
        if finished and not self.compare_video_btn.winfo_manager():
            self.compare_video_btn.pack(side="bottom", fill="x", pady=(self.px(4), 0), before=self.preview_row)
        elif not finished:
            self.compare_video_btn.pack_forget()
        if finished and not self.post_btn.winfo_manager():
            self.post_btn.pack(side="bottom", fill="x", pady=(self.px(4), 0), before=self.preview_row)
        elif not finished:
            self.post_btn.pack_forget()
        self.place_finished()
        self.enabled(self.title_entry, editable)
        valid_reference = not isinstance(self.edit_reference, str) or self.downloaded_reference is not None
        self.enabled(self.edit_btn, bool(self.parts) and not self.busy and valid_reference)
        self.edit_btn.configure(text="Baixando referência…" if self.reference_ticket is not None else "3. Criar meu Reel")
        self.enabled(self.play_btn, self.result is not None)
        self.enabled(self.edit_reference_file_btn, not self.busy)
        self.enabled(self.edit_reference_link_btn, not self.busy)
        self.enabled(self.edit_reference_entry, not self.busy)
        self.enabled(self.edit_reference_clear_btn, not self.busy and self.edit_reference is not None)
        if isinstance(self.edit_reference, Path):
            name = self.edit_reference.name
            label = name if len(name) <= 25 else name[:24] + "…"
        elif self.reference_ticket is not None:
            label = "Baixando…"
        elif self.reference_download_error:
            label = "Erro no download"
        else:
            label = "Vídeo baixado" if self.downloaded_reference is not None else "Cole o link aqui"
        self.edit_reference_label.set(label if label != "Cole o link aqui" else "Opcional")
        visual_only = bool(self.parts) and all(part in self.visual_parts or part.suffix.casefold() in PHOTO_SUFFIXES
                                               for part in self.parts)
        if visual_only:
            self.mode.set("visual")
        visual = self.mode.get() == "visual"
        self.enabled(self.music_btn, not self.busy)
        self.enabled(self.clear_music_btn, not self.busy and self.music is not None)
        self.music_label.set(elide(self.list_font, self.music.name, self.px(250)) if self.music else
                             ("Opcional. Substitui o som dos vídeos." if visual else
                              "Opcional. Baixa quando alguém fala."))
        self.mode_detail.set("Junta as cenas com música opcional." if visual else "Corta pausas e cria legendas.")
        for button in self.mode_buttons:
            self.enabled(button, not self.busy and (not visual_only or str(button.cget("value")) != "fala"))
        for button in self.preset_buttons.values():
            self.enabled(button, not self.busy)
        self.settings.lock(self.busy)
        self.enabled(self.caption_btn, not self.busy)
        self.enabled(self.voice_btn, not self.busy and self.music is not None)
        self.sync_actions()
        self.paint_stage()

    def sync_actions(self) -> None:
        """Um só destaque por vez: criar enquanto há arquivos; depois de pronto, assistir."""
        finished = self.result is not None and not self.parts and not self.busy
        self.play_btn.configure(style="Bg.Primary.TButton" if finished else "Bg.TButton")
        self.edit_btn.configure(style="Bg.TButton" if finished else "Bg.Primary.TButton")
        pair = self.compare_pair
        if pair and not self.busy and all(path.is_file() for path in pair):
            if not self.compare_btn.winfo_manager():
                self.compare_btn.pack(side="right", padx=(0, self.px(8)), after=self.play_btn)
        else:
            self.compare_btn.pack_forget()

    def refresh_list(self, selection=0) -> None:
        self.tree.delete(*self.tree.get_children())
        for index in range(len(self.parts)):
            self.tree.insert("", "end", iid=str(index))
        self.name_parts()
        self.part_count.set("" if not self.parts else "1 arquivo" if len(self.parts) == 1
                            else f"{len(self.parts)} arquivos")
        if self.parts:
            selection = str(max(0, min(selection, len(self.parts) - 1)))
            self.tree.selection_set(selection)
            self.tree.focus(selection)
            self.tree.see(selection)
            self.empty_list.place_forget()
        else:
            self.place_empty()
        self.sync()

    def name_parts(self) -> None:
        """Preenche miniaturas, nomes, durações e cortes das linhas existentes."""
        size = (self.px(32), self.px(48))
        room = max(self.px(80), self.tree.column("#0", "width") - size[0] - self.px(32))
        pictures = []
        for index, part in enumerate(self.parts):
            row = str(index)
            if not self.tree.exists(row):
                continue
            found = self.thumbnails.get(part, self.tools)
            image, duration = found if found else (None, None)
            photo = part.suffix.casefold() in PHOTO_SUFFIXES
            picture = thumbnail_picture(self.window, image, *size, video=not photo)
            pictures.append(picture)
            trim = self.trims.get(part)
            if photo:
                detail = "Foto"
            else:
                used = (f"corte {mark_text(trim[0])} – {mark_text(trim[1]) if trim[1] is not None else 'fim'}"
                        if trim else "inteiro")
                detail = f"{clock(duration)} · {used}" if duration else used.capitalize()
            if part in self.visual_parts:
                detail = f"Apoio · {detail}"
            name = elide(self.list_font, f"{index + 1}. {part.name}", room)
            self.tree.item(row, image=picture,
                           text=f"  {name}\n  {elide(self.list_font, detail, room)}")
        self.part_pictures = pictures

    def show_status(self, text: str, error=False) -> None:
        self.status_is_error = bool(error)
        self.status_line.configure(fg=theme.ERROR if error else theme.TEXT)
        self.status.set(text)
        if error:
            self.error_badge.pack(side="left", anchor="n", padx=(0, self.px(6)), before=self.status_line)
        else:
            self.error_badge.pack_forget()

    def show_progress(self) -> None:
        self.progress.pack(in_=self.progress_slot, fill="x", pady=(self.px(3), 0))

    def begin_edit_progress(self, status: str, *, with_speech: bool, analyze=False, caption=False) -> None:
        self.compare_pair = None
        self.compare_btn.pack_forget()
        plan = ["prepare"]
        if analyze:
            plan.append("analyze")
        if caption:
            plan.append("caption")
        if with_speech:
            plan.append("transcribe")
        plan.extend(("segments", "render", "validate"))
        self.edit_clock = PausableClock()
        self.edit_progress = ProgressEstimator(with_speech=with_speech, plan=plan, clock=self.edit_clock)
        self.next_progress_refresh = 0.0
        self.progress.stop()
        self.progress.configure(mode="determinate", value=0)
        self.show_progress()
        self.progress_line.pack(side="right", anchor="n", padx=(self.px(16), 0), before=self.status_line)
        self.live.start(plan, with_speech)
        self.show_status(status)
        self.refresh_details()
        self.refresh_edit_progress()

    def refresh_edit_progress(self) -> None:
        if self.edit_progress is None or self.edit_clock.since is not None:
            return
        snapshot = self.edit_progress.snapshot()
        self.progress.configure(value=snapshot.progress * 100)
        elapsed = time_label(int(snapshot.elapsed_seconds))
        remaining = snapshot.remaining_seconds
        if remaining is None:
            prediction = "Calculando tempo restante…"
        elif remaining < 10:
            prediction = "Faltam menos de 10 s"
        else:
            prediction = f"Faltam cerca de {time_label(round(remaining / 5) * 5)}"
        self.progress_stats.set(f"{prediction}  ·  Tempo decorrido {elapsed}")
        self.next_progress_refresh = monotonic() + 0.5

    def finish_edit_progress(self, success: bool) -> None:
        self.live.stop()
        self.close_review()
        if self.edit_progress is None:
            return
        if success:
            self.edit_progress.finish()
        else:
            self.edit_progress.fail()
        snapshot = self.edit_progress.snapshot()
        self.progress.configure(value=snapshot.progress * 100)
        title = "Tempo total" if success else "Tempo decorrido"
        self.progress_stats.set(f"{title} {time_label(int(snapshot.elapsed_seconds))}")
        self.edit_progress = None

    def open_postcheck(self, video: Path | None) -> None:
        """Conferir antes de postar: só lê os arquivos e mostra o que achou."""
        if video is None or not video.is_file():
            self.show_status("O vídeo não está mais no lugar. Atualize a lista.", error=True)
            return
        if self.check_window is not None and self.check_window.winfo_exists():
            self.check_window.destroy()
        panel = self.check_window = reels_sheet.Sheet(self.window)
        theme.window(panel, "Conferir antes de postar")
        panel.bind("<Escape>", lambda _event: panel.destroy())
        close = self.button(panel, "Fechar", panel.destroy, style="Bg.TButton")
        close.pack(side="bottom", anchor="e", padx=self.px(16), pady=self.px(16))
        page = theme.ScrollPage(panel)
        page.pack(fill="both", expand=True)
        outer = tk.Frame(page.inner, bg=theme.BG)
        outer.pack(fill="both", expand=True, padx=self.px(16), pady=(self.px(16), 0))
        self.label(outer, "Conferir antes de postar", size=16, bg=theme.BG, bold=True).pack(anchor="w")
        self.label(outer, elide(self.list_font, video.name, self.px(480)), color=theme.MUTED, bg=theme.BG).pack(
            anchor="w", pady=(self.px(2), self.px(10)))
        card = theme.Card(outer)
        card.pack(fill="x")
        summary = tk.StringVar(master=panel, value="Conferindo o vídeo… Leva alguns segundos.")
        status = self.flow(card.body, variable=summary, color=theme.TEXT, bold=True)
        status.pack(fill="x")
        events: Queue = Queue()
        root, reference = self.root, self.references.get(video)

        def work() -> None:
            try:
                import reels_postcheck
                events.put((True, reels_postcheck.check(root, video, reference=reference)))
            except Exception as error:
                from reels_compare import CompareError
                events.put((False, str(error) if isinstance(error, CompareError)
                            else "Não consegui conferir este vídeo. Tente de novo."))
                events.put((None, traceback.format_exc()))

        def poll() -> None:
            if not panel.winfo_exists():
                return
            try:
                good, result = events.get_nowait()
            except Empty:
                panel.after(100, poll)
                return
            if not good:
                status.configure(fg=theme.ERROR)
                summary.set(f"⚠ Erro: {result}")
                return
            summary.set(result["summary"])
            for item in result["checks"]:
                level = str(getattr(item, "level", None) or item["level"])
                title = getattr(item, "title", None) or item["title"]
                text = getattr(item, "text", None) or item["text"]
                tk.Frame(card.body, bg=theme.BORDER, height=1).pack(fill="x", pady=self.px(8))
                row = tk.Frame(card.body, bg=theme.CARD)
                row.pack(fill="x")
                self.label(row, title, bold=True).pack(side="left")
                fine = level == "certo"
                self.label(row, "✓ Certo" if fine else "⚠ Atenção", color=theme.GOOD if fine else theme.ERROR,
                           bold=True).pack(side="right")
                self.flow(card.body, text).pack(fill="x", pady=(self.px(2), 0))
            page.request()
            theme.fit(panel, 560, parent=self.window)

        Thread(target=work, daemon=True).start()
        page.request()
        theme.fit(panel, 560, 420, parent=self.window)
        close.focus_set()
        poll()

    def review_captions_window(self, folder: Path) -> None:
        """O motor está parado esperando: mostra a legenda para a pessoa corrigir."""
        from reels_caption_review import read_request, send_answer

        try:
            lines = read_request(folder)
        except (OSError, ValueError, KeyError):
            self.history.append(traceback.format_exc())
            with suppress(OSError):
                send_answer(folder, None)
            return
        self.close_review()
        self.edit_clock.pause()
        self.show_status("Aguardando você conferir a legenda")
        self.progress_stats.set("Tempo parado enquanto você confere")
        self.review_folder = folder
        panel = self.review_window = reels_sheet.Sheet(self.window)
        theme.window(panel, "Confira a legenda")
        actions = tk.Frame(panel, bg=theme.BG)
        actions.pack(side="bottom", fill="x", padx=self.px(16), pady=self.px(16))
        head = tk.Frame(panel, bg=theme.BG)
        head.pack(side="top", fill="x", padx=self.px(16), pady=(self.px(16), self.px(8)))
        self.label(head, "Confira a legenda", size=16, bg=theme.BG, bold=True).pack(anchor="w")
        self.flow(head, "Corrija o que o app ouviu errado. Uma linha vazia fica sem legenda.",
                  bg=theme.BG).pack(fill="x")
        page = theme.ScrollPage(panel)
        page.pack(fill="both", expand=True)
        rows = tk.Frame(page.inner, bg=theme.BG)
        rows.pack(fill="x", padx=self.px(16))
        rows.grid_columnconfigure(1, weight=1)
        self.review_entries = []
        for index, line in enumerate(lines):
            self.label(rows, f"{mark_text(line['start'])} – {mark_text(line['end'])}", color=theme.MUTED,
                       bg=theme.BG).grid(row=index, column=0, sticky="w", padx=(0, self.px(12)), pady=self.px(3))
            entry = ttk.Entry(rows, font=theme.BODY, width=10)
            entry.insert(0, line["text"])
            entry.grid(row=index, column=1, sticky="ew", pady=self.px(3))
            self.review_entries.append(entry)

        def answer(texts) -> None:
            try:
                send_answer(folder, texts)
            except OSError:
                self.show_status("A edição não está mais esperando a legenda.", error=True)
            else:
                self.show_status("Continuando a edição…")
            self.close_review()

        def dismiss() -> None:
            if messagebox.askyesno("Confira a legenda", "Fechar e usar a legenda como está?", parent=panel):
                answer(None)

        self.review_continue = self.button(actions, "Continuar com estas legendas",
                                           lambda: answer([entry.get() for entry in self.review_entries]),
                                           style="Bg.Primary.TButton")
        self.review_continue.pack(side="right")
        self.button(actions, "Usar como está", lambda: answer(None), style="Bg.TButton").pack(
            side="right", padx=(0, self.px(8)))
        panel.protocol("WM_DELETE_WINDOW", dismiss)
        panel.bind("<Escape>", lambda _event: dismiss())
        theme.fit(panel, 640, 560, parent=self.window)
        panel.lift()
        if self.review_entries:
            self.review_entries[0].focus_set()

    def close_review(self) -> None:
        panel, self.review_window = self.review_window, None
        if self.edit_progress is not None:
            self.edit_clock.resume()
        if panel is not None and panel.winfo_exists():
            panel.destroy()

    def add(self) -> None:
        names = filedialog.askopenfilenames(parent=self.window, title="Escolha seus vídeos e fotos",
                                           filetypes=[("Vídeos e fotos", ("*.mp4", "*.mov", "*.mkv", "*.webm",
                                                                          *PHOTO_PATTERNS)), *MEDIA_FILE_TYPES[1:]])
        if names:
            self.add_paths(names)

    def paste_photo_link(self) -> None:
        try:
            text = self.window.clipboard_get().strip()
        except tk.TclError:
            text = ""
        if not self.busy and self.photo_ticket is None:
            self.photo_link.set(text if len(text) <= 2000 and "\n" not in text else "")
            self.photo_link_entry.icursor("end")
        self.add_photo_link(text)

    def add_photo_link(self, text: str) -> None:
        """Baixa a foto do link e acrescenta às mídias desta edição."""
        if self.busy or self.photo_ticket is not None:
            return
        from reels_photo_link import PhotoLinkError, address_from, fetch
        try:
            address_from(text)
        except PhotoLinkError as error:
            self.show_status(str(error), error=True)
            return
        ticket = self.photo_ticket = object()
        self.preparing.add(ticket)
        self.show_status("Procurando a foto…")
        self.sync()

        def work() -> None:
            try:
                result = fetch(self.root, text, lambda message: self.events.put(("status", message)))
            except PhotoLinkError as error:
                result = str(error)
            except Exception:
                self.events.put(("log", traceback.format_exc()))
                result = "Não consegui baixar essa foto. Salve no computador e use Adicionar arquivos."
            self.events.put(("photo_link", (ticket, result)))

        Thread(target=work, daemon=True).start()

    def dropped(self, names) -> None:
        video = next((Path(name) for name in names if Path(name).suffix.lower() in MEDIA_SUFFIXES
                      and Path(name).is_file()), None)
        if self.pages["ideas"].winfo_manager() and video is not None:
            self.ideas.search(video.resolve())
        elif (self.pages["photo"].winfo_manager() and video is not None
              and video.suffix.casefold() in PHOTO_SUFFIXES):
            self.photo_page.open_photo(video.resolve())
        else:
            self.add_paths(names)

    def tune(self) -> None:
        """Abre a parte escolhida na aba própria: foto em Editar foto, vídeo em Cortar vídeo."""
        index = self.selected()
        if self.busy or self.staged is not None or index is None or index >= len(self.parts):
            return
        part = self.parts[index]
        if part.suffix.casefold() in PHOTO_SUFFIXES:
            self.show_page("photo")
            self.photo_page.open_photo(part, back=index)
        else:
            self.show_page("cut")
            self.cutter.open_video(part)

    def replace_photo(self, index: int, old: Path, new: Path) -> None:
        """Põe a foto editada no lugar da original na lista, na mesma posição."""
        old, new = Path(old), Path(new)
        if self.busy:
            messagebox.showinfo("Editar foto", "A foto foi salva. Espere o Reel ficar pronto para colocá-la.",
                                parent=self.window)
            return
        if self.staged is not None:  # a pasta pendente já tem as cópias: trocar aqui não entraria no vídeo
            self.show_page("edit")
            self.show_status("A foto foi salva. A edição retomada não aceita troca: termine este Reel antes.")
            return
        if not (0 <= index < len(self.parts) and self.parts[index] == old):
            self.add_paths([str(new)])
            return
        reels_draft.forget_steps(self)
        self.parts[index] = new
        if old in self.visual_parts:
            self.visual_parts.discard(old)
            self.visual_parts.add(new)
        if old in self.trims:
            self.trims[new] = self.trims.pop(old)
        self.show_page("edit")
        self.refresh_list(index)
        self.show_status("Foto editada colocada no lugar da original.")

    def add_paths(self, names) -> None:
        if self.busy:
            self.window.bell()
            return
        added = [Path(name).resolve() for name in names if Path(name).suffix.lower() in MEDIA_SUFFIXES
                 and Path(name).is_file()]
        recordings = [Path(name).resolve() for name in names
                      if Path(name).suffix.lower() in {".webm", ".mkv"} and Path(name).is_file()]
        if recordings and not added:
            from reels_cut_window import prepare_for_reel
            self.show_page("edit")
            self.show_status("Preparando a gravação…")
            prepare_for_reel(self, recordings)
            return
        if not added:
            self.show_status("Escolha um vídeo MP4/MOV ou uma foto JPG, PNG, HEIC ou outro formato compatível.", error=True)
            return
        self.show_page("edit")
        if self.staged is not None:
            self.parts.clear()
            self.trims.clear()
            self.visual_parts.clear()
            self.staged = None
            self.project_title.set("")
        reels_draft.forget_steps(self)
        seen = {os.path.normcase(str(p)) for p in self.parts}
        for part in sorted(added, key=name_order):
            key = os.path.normcase(str(part))
            if key not in seen:
                self.parts.append(part)
                seen.add(key)
        self.hint.set(FOLDER_HINT)
        self.show_status("Confira a ordem e o tipo de vídeo. Depois clique em Criar meu Reel.")
        self.refresh_list()
        # Só onde as ferramentas existem: confere se algum vídeo precisa ser convertido antes.
        check = [part for part in added if part.suffix.lower() in VIDEO_SUFFIXES and part.stat().st_size]
        if (recordings or check) and (self.tools / "ffprobe.exe").is_file():
            from reels_cut_window import prepare_for_reel
            prepare_for_reel(self, recordings + check)

    def resume(self) -> None:
        inbox = self.root / "Brutos"
        name = filedialog.askdirectory(parent=self.window, title="Escolha a pasta da edição pendente dentro de Brutos",
                                       initialdir=inbox)
        if not name:
            return
        folder = Path(name).resolve()
        if folder.parent != inbox.resolve():
            messagebox.showinfo("Retomar edição", f"Escolha uma pasta dentro de {self.root / 'Brutos'}.", parent=self.window)
            return
        files = sorted((p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in MEDIA_SUFFIXES), key=name_order)
        if not files:
            messagebox.showinfo("Retomar edição", "Essa pasta ainda não tem vídeos ou fotos compatíveis.",
                                parent=self.window)
            return
        reels_draft.forget_steps(self)
        self.staged, self.parts = folder, files
        self.show_page("edit")
        settings, self.trims = load_project(self.root, folder, files)
        marked = settings.get("partes_visuais")
        names = set(name.casefold() for name in marked if isinstance(name, str)) if isinstance(marked, list) else set()
        self.visual_parts = {part for part in files if part.name.casefold() in names}
        if type(settings.get("fala")) is bool:
            self.mode.set("fala" if settings["fala"] else "visual")
        if type(settings.get("nivelar")) is bool:
            self.normalize.set(settings["nivelar"] if settings.get("fala") else True)
        self.reduce_noise.set(settings.get("reduzir_ruido") is True)
        framing = settings.get("enquadramento")
        self.framing.set(framing if framing in ("auto", "cover", "fit", "subject") else "auto")
        self.edit_reference = None
        self.downloaded_reference = None
        self.reference_ticket = None
        self.reference_download_error = False
        reference = settings.get("referencia")
        if isinstance(reference, dict) and isinstance(reference.get("valor"), str) and reference["valor"]:
            if reference.get("tipo") == "link":
                self.edit_reference = reference["valor"]
            elif reference.get("tipo") == "arquivo":
                self.edit_reference = Path(reference["valor"])
        self.edit_reference_link.set(self.edit_reference if isinstance(self.edit_reference, str) else "")
        if type(settings.get("destaque")) is bool:
            self.highlight.set(settings["destaque"])
        resolution = settings.get("resolucao")
        self.export_quality.set(resolution if isinstance(resolution, str) and resolution in EXPORT_QUALITIES else "1080p")
        self.match_caption_style.set(settings.get("legenda_referencia") is not False)
        self.match_look.set(settings.get("copiar_aparencia") is not False)
        text = settings.get("texto_abertura")
        self.opening_caption = text if isinstance(text, str) and len(text) <= 170 else ""
        self.caption_options = CaptionOptions.from_record(settings.get("opcoes_legenda"))
        if isinstance(settings.get("volume_musica"), str) and settings["volume_musica"] in MUSIC_LEVELS:
            self.music_level.set(settings["volume_musica"])
        saved_transition = settings.get("transicao")
        self.choose_look(settings.get("filtro"),
                         next((name for name, value in TRANSITION_CHOICES.items() if value == saved_transition), ""))
        self.beat_sync.set(settings.get("batida") is True)
        self.music = Path(settings["musica"]) if isinstance(settings.get("musica"), str) else None
        self.project_title.set(folder.name)
        self.hint.set("Esta pasta já tem as cópias na ordem em que serão editadas.")
        self.show_status("Escolha o tipo de vídeo e clique em Criar meu Reel para continuar.")
        self.refresh_list()
        if isinstance(self.edit_reference, str):
            self.use_edit_reference(self.edit_reference)

    def choose_look(self, look, transition: str) -> None:
        """Filtro e transição vindos de um projeto guardado; valor estranho volta ao padrão."""
        self.color_filter.set(look if isinstance(look, str) and look in FILTERS else "Original")
        self.transition.set(transition if transition in TRANSITION_CHOICES else "Automática")

    def default_look(self) -> None:
        """Como um vídeo novo começa: sem filtro e com a transição escolhida em Configurações."""
        value = reels_prefs.get(self.root, "transicao")
        self.choose_look("Original", next(name for name, key in TRANSITION_CHOICES.items() if key == value))

    def after_ready(self) -> None:
        """O que a pessoa pediu para acontecer quando o vídeo fica pronto."""
        if reels_prefs.get(self.root, "aviso_som"):
            try:
                import winsound
                winsound.MessageBeep(winsound.MB_ICONASTERISK)
            except (ImportError, RuntimeError, OSError):
                self.window.bell()
        if reels_prefs.get(self.root, "abrir_pronto") and self.result is not None and self.result.is_file():
            self.window.after(200, self.video_preview, self.result)

    def choose_music(self) -> None:
        audio_types = ("*.mp3", "*.wav", "*.m4a", "*.aac", "*.flac", "*.ogg")
        video_types = ("*.mp4", "*.mov")
        path = filedialog.askopenfilename(parent=self.window, title="Escolha uma música ou um vídeo para usar o áudio",
                                          filetypes=[("Áudio ou vídeo", audio_types + video_types),
                                                     ("Arquivos de áudio", audio_types),
                                                     ("Vídeo de referência", video_types)])
        if path:
            self.use_music(Path(path).resolve())

    def use_music(self, path: Path) -> bool:
        if self.busy:
            self.show_status("Espere a edição atual terminar antes de escolher outra trilha.")
            return False
        inspector = self.root / "Ferramentas" / "ffmpeg" / "ffprobe.exe"
        try:
            info = subprocess.run([str(inspector), "-v", "error", "-select_streams", "a:0",
                                   "-show_entries", "stream=index", "-of", "csv=p=0", str(path)],
                                  capture_output=True, check=True, timeout=6,
                                  creationflags=subprocess.CREATE_NO_WINDOW)
            if not info.stdout.strip():
                self.show_status("Esse arquivo não tem áudio. Escolha outra trilha ou outro vídeo.", error=True)
                return False
        except (OSError, subprocess.SubprocessError):
            self.show_status("Não consegui ler o áudio desse arquivo. Tente outro arquivo de música ou vídeo.", error=True)
            return False
        self.music = path
        self.sync()
        self.show_status("Trilha selecionada. O volume fica em Configurações.")
        return True

    def clear_music(self) -> None:
        self.music = None
        self.sync()

    def move(self, shift: int) -> None:
        index = self.selected()
        if index is None or not 0 <= index + shift < len(self.parts):
            return
        reels_draft.remember_step(self)
        self.parts[index], self.parts[index + shift] = self.parts[index + shift], self.parts[index]
        self.refresh_list(index + shift)

    def remove(self) -> None:
        index = self.selected()
        if index is not None:
            reels_draft.remember_step(self)
            removed = self.parts.pop(index)
            self.trims.pop(removed, None)
            self.visual_parts.discard(removed)
            self.refresh_list(index)
            self.show_status("Arquivo tirado da lista. Ctrl+Z traz de volta.")

    def clear_project(self) -> None:
        """Começar do zero: esvazia o que está sendo montado. Os arquivos continuam no computador."""
        if self.busy:
            return
        self.parts.clear()
        self.trims.clear()
        self.visual_parts.clear()
        self.staged = self.music = None
        self.project_title.set("")
        self.opening_caption = ""
        self.use_edit_reference(None)
        self.default_look()
        reels_draft.forget_steps(self)
        self.refresh_list()
        reels_draft.keep(self)
        self.show_status("Adicione os vídeos para começar.")

    def undo_key(self, event) -> str | None:
        """Ctrl+Z desfaz na lista; dentro de um campo de texto ou em outra aba, não mexe."""
        if not self.pages["edit"].winfo_manager() or not isinstance(event.widget, (tk.Misc,)):
            return None
        if event.widget.winfo_toplevel() is not self.window or event.widget.winfo_class() in ("TEntry", "Entry", "Text"):
            return None
        reels_draft.undo(self)
        return "break"

    def add_support(self, path: Path, duration: float) -> None:
        selected = self.selected()
        position = selected + 1 if selected is not None else len(self.parts)
        reels_draft.forget_steps(self)
        self.parts.insert(position, path)
        self.visual_parts.add(path)
        if duration > 3.0:
            self.trims[path] = (0.0, 3.0)
        self.refresh_list(position)
        self.show_status("Cena de apoio adicionada. Use Ver e cortar para escolher o trecho.")

    def edit_support(self) -> None:
        if self.busy or self.staged is not None:
            return
        if not self.accept_edit_reference_link():
            self.edit_reference_entry.focus_set()
            return
        from reels_support import open_support

        if self.support_panel is not None and self.support_panel.winfo_exists():
            self.support_panel.lift()
            return
        reference = self.downloaded_reference if isinstance(self.edit_reference, str) else self.edit_reference
        if isinstance(self.edit_reference, str) and reference is None:
            self.show_status("Aguarde a referência baixar. Se houver um erro, cole o link de novo.")
            return
        if isinstance(reference, Path) and reference.suffix.casefold() in PHOTO_SUFFIXES:
            reference = None
        reaction = None
        if reference is not None and len(self.parts) == 1 and self.parts[0].suffix.casefold() in PHOTO_SUFFIXES:
            reaction = lambda: reels_export.ask_reel(self, lambda: self.start_photo_reaction(reference))
        self.support_panel = open_support(self.window, self.root, reference, self.add_support, photo_reaction=reaction)

    def start_photo_reaction(self, reference: Path | str, *, automatic_project: Project | None = None) -> None:
        if self.busy or len(self.parts) != 1 or self.parts[0].suffix.casefold() not in PHOTO_SUFFIXES:
            return
        photo = self.parts[0]
        if automatic_project is None:
            caption = self.opening_caption or None
            try:
                name = self.resolve_project_name()
            except ValueError as error:
                self.show_status(str(error), error=True)
                self.title_entry.focus_set()
                return
        else:
            caption = automatic_project.opening_caption or None
            name = automatic_project.name
        resolution = automatic_project.resolution if automatic_project is not None else self.export_quality.get()
        match_style = (automatic_project.match_caption_style if automatic_project is not None
                       else self.match_caption_style.get())
        caption_options = (automatic_project.caption_options if automatic_project is not None
                           else self.caption_options)

        review = self.review_captions.get()
        look = automatic_project.color_filter if automatic_project is not None else self.color_filter.get()

        from reels_reaction import ReactionUnavailable, render_photo_reaction

        def report(message: str) -> None:
            lower = message.casefold()
            self.events.put(("log", message))
            if lower.startswith("montando a foto"):
                self.events.put(("edit_progress", ("render", None, "Exportando o vídeo final…")))
            elif lower.startswith("conferindo o vídeo"):
                self.events.put(("edit_progress", ("validate", None, message)))
            elif lower.startswith(("lendo a legenda", "conferindo a letra")):
                self.events.put(("edit_progress", ("caption", None, message)))
            elif lower.startswith("suavizando a mudança"):
                self.events.put(("edit_progress", ("segments", None, message)))
            else:
                self.events.put(("status", message))

        def frame_progress(done: int, total: int) -> None:
            self.events.put(("live_total", total / VIDEO_FPS))
            send_export_progress(self.events, done, total)

        transition = (automatic_project.transition if automatic_project is not None
                      else TRANSITION_CHOICES.get(self.transition.get(), "auto"))

        post = automatic_project.post if automatic_project is not None else reels_post_fit.chosen(self.root)
        small = automatic_project.small if automatic_project is not None else self.save_small
        quality = automatic_project.quality if automatic_project is not None else self.save_quality

        def work() -> None:
            try:
                options = {}
                if transition != "auto":
                    options["transition"] = transition
                if resolution != "1080p":
                    options["resolution"] = resolution
                if not match_style:
                    options["match_caption_style"] = False
                if automatic_project is not None and caption is not None:
                    options["require_photo_reaction"] = True
                elif automatic_project is None and caption is None:
                    options["require_photo_reaction"] = False
                if caption_options.has_overrides:
                    options["caption_options"] = caption_options
                with ExitStack() as stack:
                    if review and caption is None:
                        from reels_caption_review import ask_text

                        (self.root / "Temp").mkdir(exist_ok=True)
                        answers = Path(stack.enter_context(tempfile.TemporaryDirectory(
                            prefix="revisar_abertura_", dir=self.root / "Temp")))
                        options["review_caption"] = lambda text, seconds: ask_text(
                            answers, text, seconds, lambda: self.events.put(("caption_review", answers)))
                    live = live_folder(self.root, stack)
                    if live is not None:
                        options["live"] = live
                        self.events.put(("live_folder", live))
                    source = photo
                    if look != "Original":
                        (self.root / "Temp").mkdir(exist_ok=True)
                        source = filtered_photo(photo, look, Path(stack.enter_context(
                            tempfile.TemporaryDirectory(prefix="filtro_", dir=self.root / "Temp"))))
                    result = render_photo_reaction(self.root, source, reference, final_path(self.root, name),
                                                   caption, report, frame_progress=frame_progress, **options)
            except ReactionUnavailable as error:
                if automatic_project is None:
                    self.events.put(("error", str(error)))
                else:
                    report("A referência tem outro formato. Aplicando o ritmo e o enquadramento dela à foto…")
                    edit(self.root, automatic_project, self.events, reference_profile=error.profile,
                         completion_note="Vídeo pronto com o ritmo da referência. Para usar cenas do vídeo, abra Cenas de apoio.")
            except Exception as error:
                self.events.put(("log", traceback.format_exc()))
                self.events.put(("error", " ".join(str(error).split())[:380]))
            else:
                warning = reels_post_fit.fit(self.root, result, post, self.events)
                warning = " ".join(filter(None, (warning, reels_logo.stamp(self.root, result, self.events)))) or None
                warning = " ".join(filter(None, (warning, reels_export.finish(self.root, result, small, quality,
                                                                              self.events)))) or None
                warning = " ".join(filter(None, (warning, reels_prefs.copy_ready(self.root, result)))) or None
                self.events.put(("done", (result, f"Vídeo pronto! {warning}") if warning else result))

        if automatic_project is None:
            self.pending_reference = self.video_reference(reference)
        self.history.clear()
        self.busy = True
        self.sync()
        self.begin_edit_progress("Identificando o corte entre a abertura e a reação…", with_speech=False,
                                 analyze=True, caption=caption is None or bool(caption.strip()))
        self.edit_progress.update("analyze")
        Thread(target=work, daemon=True).start()

    @staticmethod
    def video_reference(reference) -> Path | None:
        return reference if isinstance(reference, Path) and reference.suffix.casefold() in VIDEO_SUFFIXES else None

    def compare_last(self) -> None:
        if self.compare_pair:
            self.open_comparison(self.compare_pair[1], self.compare_pair[0])

    def open_comparison(self, result: Path, reference: Path | None = None) -> None:
        panel = self.compare_panel
        if panel is not None and panel.alive():
            panel.window.deiconify()
            panel.window.lift()
            if panel.result == result or panel.job is not None:
                if panel.result != result:
                    panel.status.set("Espere esta comparação terminar para abrir outra.")
                return
            panel.close()
        reference = reference or self.references.get(result)
        if reference is None or not reference.is_file():
            saved = self.root / "Referencias"
            chosen = filedialog.askopenfilename(parent=self.window, title="Escolha o vídeo de referência",
                                                initialdir=saved if saved.is_dir() else None,
                                                filetypes=VIDEO_FILE_TYPES)
            if not chosen:
                return
            reference = Path(chosen)
        self.references[result] = reference
        self.compare_panel = CompareWindow(self, reference, result)

    def preview(self) -> None:
        if not self.parts and not self.busy and self.result is not None and self.result.is_file():
            self.video_preview(self.result)
            return
        index = self.selected()
        if index is not None and index < len(self.parts):
            part = self.parts[index]
            source = part if not self.staged or part.parent == self.staged else self.staged / part_name(part, index + 1)
            if source.suffix.casefold() in PHOTO_SUFFIXES:
                self.photo_preview(source)
                return
            def on_trim(start: float, end: float | None) -> None:
                if self.busy or part not in self.parts:
                    return
                if start <= 0 and end is None:
                    self.trims.pop(part, None)
                else:
                    self.trims[part] = (start, end)
                self.refresh_list(self.parts.index(part))
                self.show_status("Corte salvo para a próxima edição.")
            self.video_preview(source, *self.trims.get(part, (0.0, None)), on_trim=None if self.busy else on_trim)

    def photo_preview(self, source: Path) -> None:
        from reels_photos import read_photo

        try:
            with read_photo(source, max_edge=840) as original:
                from PIL import ImageTk
                photo = tinted(original, self.color_filter.get())
                photo.thumbnail((min(820, self.window.winfo_screenwidth() - 70),
                                 min(600, self.window.winfo_screenheight() - 120)))
                rendered = ImageTk.PhotoImage(photo, master=self.window)
        except (OSError, ValueError, ImportError) as exc:
            self.show_status(str(exc), error=True)
            return
        panel = reels_sheet.Sheet(self.window)
        theme.window(panel, source.name)
        panel.transient(self.window)
        image = tk.Label(panel, image=rendered, bg=theme.BG, borderwidth=0)
        image.image = rendered
        image.pack(padx=self.px(12), pady=self.px(12))
        panel.bind("<Escape>", lambda _event: panel.destroy())
        panel.focus_set()

    def video_preview(self, file: Path | None, start=0.0, end=None, *, on_trim=None) -> None:
        if file is None:
            return
        try:
            from reels_preview import open_preview
            open_preview(self.window, file, self.tools / "ffmpeg.exe", self.tools / "ffprobe.exe", start, end, on_trim)
        except (ImportError, OSError, RuntimeError, ValueError) as exc:
            messagebox.showinfo("Ver vídeo", f"Não consegui abrir a prévia: {exc}", parent=self.window)

    def reference_from_link(self) -> None:
        link = self.reference_link.get().strip()
        if not link:
            self.reference_hint.set("Cole o link do vídeo no campo acima para criar o roteiro.")
            self.reference_entry.focus_set()
            return
        if (self.reference_panel is not None and self.reference_panel.winfo_exists()
                and getattr(self.reference_panel, "reference_running", False)):
            self.reference_hint.set("O roteiro anterior ainda está sendo gerado. Tente o novo link quando terminar.")
            self.reference()
            return
        self.reference_hint.set(REFERENCE_LINK_HINT)
        self.reference(initial_link=link)

    def choose_reference_video(self) -> None:
        saved = self.root / "Referencias"
        path = filedialog.askopenfilename(parent=self.window, title="Escolha o vídeo de referência",
                                          initialdir=saved if saved.is_dir() else None,
                                          filetypes=VIDEO_FILE_TYPES)
        if path:
            self.reference(initial_video=Path(path))

    def use_edit_reference(self, source: Path | str | None) -> bool:
        from reels_links import LinkReferenceError, link_from_paste, prepare_saved_reference

        if self.busy:
            return False
        self.show_page("edit")
        try:
            if isinstance(source, Path):
                source = source.resolve(strict=True)
                if not source.is_file() or source.suffix.lower() not in MEDIA_SUFFIXES:
                    raise ValueError("Escolha um vídeo ou uma foto como referência.")
            elif source is not None:
                source = link_from_paste(source)
        except OSError:
            self.show_status("O vídeo de referência não está disponível. Escolha o arquivo novamente.", error=True)
            return False
        except (ValueError, LinkReferenceError) as exc:
            self.show_status(str(exc), error=True)
            return False
        if (isinstance(source, str) and source == self.edit_reference
                and (self.reference_ticket is not None or (self.downloaded_reference is not None
                                                            and self.downloaded_reference.is_file()))):
            self.edit_reference_link.set(source)
            self.edit_reference_entry.icursor(0)
            return True
        self.edit_reference = source
        self.downloaded_reference = None
        self.reference_ticket = None
        self.reference_download_error = False
        self.edit_reference_link.set(source if isinstance(source, str) else "")
        self.edit_reference_entry.icursor(0)
        if isinstance(source, str):
            ticket = self.reference_ticket = object()
            self.sync()
            self.show_status("Baixando o vídeo de referência… Você já pode adicionar a foto ou os vídeos.")

            def download() -> None:
                try:
                    ready = prepare_saved_reference(self.root, source, lambda message: self.events.put(
                        ("reference_progress", (ticket, message))))
                except Exception as error:
                    self.events.put(("reference_error", (ticket, str(error))))
                else:
                    self.events.put(("reference_ready", (ticket, ready)))

            try:
                Thread(target=download, daemon=True).start()
            except RuntimeError:
                self.events.put(("reference_error", (ticket, "O download não conseguiu começar.")))
            return True
        self.sync()
        if isinstance(source, Path) and source.suffix.casefold() in PHOTO_SUFFIXES:
            status = "O app vai usar o enquadramento da foto como referência."
        else:
            status = ("O app vai analisar o ritmo e o formato da referência ao criar o Reel."
                      if source is not None else "Referência removida desta edição.")
        self.show_status(status)
        return True

    def choose_edit_reference(self) -> None:
        saved = self.root / "Referencias"
        path = filedialog.askopenfilename(parent=self.window, title="Escolha um vídeo ou foto de referência",
                                          initialdir=saved if saved.is_dir() else None,
                                          filetypes=MEDIA_FILE_TYPES)
        if path:
            self.use_edit_reference(Path(path))

    def accept_edit_reference_link(self) -> bool:
        link = self.edit_reference_link.get().strip()
        if link:
            return self.use_edit_reference(link)
        if isinstance(self.edit_reference, str):
            return self.use_edit_reference(None)
        return True

    def reference(self, *, initial_link: str | None = None, initial_video: Path | None = None) -> None:
        from reels_reference import open_reference
        if self.reference_panel is not None and self.reference_panel.winfo_exists():
            self.reference_panel.deiconify()
            self.reference_panel.lift()
            select = getattr(self.reference_panel, "use_reference", None)
            if select is not None and (initial_link is not None or initial_video is not None):
                select(initial_link=initial_link, initial_video=initial_video)
            return
        self.reference_panel = open_reference(self.window, self.root, self.video_preview, use_sound=self.use_music,
                                              separate_sound=self.separate_track,
                                              initial_link=initial_link, initial_video=initial_video,
                                              use_for_edit=self.use_edit_reference)

    def separate_track(self, path: Path) -> bool:
        if self.busy:
            return False
        if not path.is_file():
            self.show_status("Escolha um arquivo local de áudio ou vídeo para separar.", error=True)
            return False

        def work() -> None:
            try:
                from reels_stems import separate
                result = separate(self.root, path, lambda line: self.events.put(("log", line)))
            except Exception as exc:
                self.events.put(("log", traceback.format_exc()))
                self.events.put(("stem_error", str(exc).splitlines()[0] if str(exc) else "Confira os Detalhes."))
            else:
                self.events.put(("stem_done", result[0]))

        self.history.clear()
        self.busy = True
        self.sync()
        self.refresh_details()
        self.progress_line.pack_forget()
        self.show_progress()
        self.progress.configure(mode="indeterminate")
        self.progress.start(40)
        self.show_status("Separando música e voz no computador. Isso pode levar alguns minutos…")
        Thread(target=work, daemon=True).start()
        return True

    def opening_caption_text(self) -> None:
        """Texto só deste vídeo; a aparência fica em Configurações."""
        parent = self.window
        if self.busy:
            return
        reference = self.downloaded_reference if isinstance(self.edit_reference, str) else self.edit_reference
        can_read = isinstance(reference, Path) and reference.suffix.casefold() in VIDEO_SUFFIXES and reference.is_file()
        dialog = reels_sheet.Sheet(parent)
        theme.window(dialog, "Texto da legenda")
        dialog.transient(parent)
        actions = tk.Frame(dialog, bg=theme.BG)
        actions.pack(side="bottom", fill="x", padx=self.px(16), pady=(0, self.px(14)))
        page = theme.ScrollPage(dialog)
        page.pack(fill="both", expand=True)
        outer = tk.Frame(page.inner, bg=theme.BG)
        outer.pack(fill="both", expand=True, padx=self.px(16), pady=self.px(14))
        self.label(outer, "Texto da legenda", size=16, bg=theme.BG, bold=True).pack(anchor="w", pady=(0, self.px(10)))
        card = theme.Card(outer)
        card.pack(fill="both", expand=True)
        frame = card.body
        self.flow(frame, "Aparece no começo do vídeo feito com uma foto e uma referência.").pack(
            fill="x", pady=(0, self.px(8)))
        entry = tk.Text(frame, width=46, height=4, wrap="word")
        theme.text_widget(entry)
        entry.configure(padx=self.px(10), pady=self.px(8), font=(theme.FONT, 11), undo=True)
        entry.pack(fill="x")
        entry.insert("1.0", self.opening_caption)
        caption_status = tk.StringVar(master=dialog, value=(
            "O campo vazio usa a leitura automática." if can_read else
            "Adicione um vídeo de referência para importar o texto."))
        self.flow(frame, variable=caption_status).pack(fill="x", pady=(self.px(8), 0))

        def save() -> None:
            caption = entry.get("1.0", "end-1c").strip()
            if len(caption) > 170:
                messagebox.showinfo("Texto da abertura", "Use até 170 caracteres.", parent=dialog)
                return
            self.opening_caption = caption
            dialog.destroy()

        def load_caption() -> None:
            if not can_read:
                return
            result = Queue()
            original = entry.get("1.0", "end-1c")
            self.enabled(read_button, False)
            caption_status.set("Lendo a legenda do vídeo de referência…")

            def work() -> None:
                try:
                    result.put(read_reference_opening_text(self.root, reference))
                except (OSError, ValueError, subprocess.SubprocessError):
                    result.put("")

            def poll_caption() -> None:
                if not dialog.winfo_exists():
                    return
                try:
                    text = result.get_nowait()
                except Empty:
                    self.window.after(100, poll_caption)
                    return
                self.enabled(read_button, True)
                if not text:
                    caption_status.set("O texto ficou difícil de ler. Você pode digitá-lo acima.")
                elif entry.get("1.0", "end-1c") != original:
                    caption_status.set("Mantive o texto que você digitou durante a leitura.")
                else:
                    entry.delete("1.0", tk.END)
                    entry.insert("1.0", text)
                    caption_status.set("Confira a grafia e salve o texto para usar na edição.")

            Thread(target=work, daemon=True).start()
            self.window.after(100, poll_caption)

        read_button = self.button(actions, "Ler da referência", load_caption, style="Bg.TButton")
        read_button.pack(side="left")
        self.enabled(read_button, can_read)
        self.button(actions, "Salvar texto", save, style="Bg.Primary.TButton").pack(side="right")
        # Tab sai da caixa de texto em vez de inserir um recuo.
        entry.bind("<Tab>", lambda event: (event.widget.tk_focusNext().focus_set(), "break")[1])
        dialog.bind("<Escape>", lambda _event: dialog.destroy())
        page.request()
        theme.fit(dialog, 500, parent=parent)
        dialog.grab_set()
        entry.focus_set()

    # ---------- Meus Reels ----------
    def draw_gallery(self, page: tk.Frame) -> None:
        side = self.px(20)
        top = tk.Frame(page, bg=theme.BG)
        top.pack(fill="x", padx=side, pady=(self.px(14), self.px(6)))
        for text, name, action in (("Abrir pasta", "folder", lambda: self.open(reels_places.videos(self.root))),
                                   ("Atualizar", "refresh", self.refresh_gallery),
                                   ("Calendário", "calendar", self.open_calendar)):
            button = self.button(top, text, action, style="Bg.TButton")
            button.pack(side="right", padx=(self.px(8), 0))
            theme.iconed(button, name, size=13)
        self.label(top, "Meus Reels", size=16, bg=theme.BG, bold=True).pack(side="left")
        self.gallery_count = tk.StringVar(master=self.window)
        self.label(top, variable=self.gallery_count, color=theme.MUTED, bg=theme.BG).pack(
            side="left", padx=(self.px(12), 0))

        footer = tk.Frame(page, bg=theme.BG)
        footer.pack(side="bottom", fill="x")
        tk.Frame(footer, bg=theme.BORDER, height=1).pack(fill="x")
        base = tk.Frame(footer, bg=theme.BG)
        base.pack(fill="x", padx=side, pady=(self.px(10), 0))
        more = tk.Frame(footer, bg=theme.BG)
        more.pack(fill="x", padx=side, pady=(self.px(6), self.px(10)))
        self.watch_btn = self.button(base, "Reproduzir", lambda: self.video_preview(self.gallery_selected()),
                                     style="Bg.Primary.TButton")
        self.watch_btn.pack(side="left")
        self.sticker_gallery_btn = self.button(base, "Figurinhas",
                                               lambda: self.open_stickers(self.gallery_selected()), style="Bg.TButton")
        self.sticker_gallery_btn.pack(side="left", padx=(self.px(10), 0))
        self.cover_btn = self.button(more, "Fazer capa", lambda: self.cover_dialog(), style="Bg.TButton")
        self.cover_btn.pack(side="left")
        self.rename_btn = self.button(more, "Mudar nome", self.rename_dialog, style="Bg.TButton")
        self.rename_btn.pack(side="left", padx=(self.px(8), 0))
        self.delete_btn = self.button(more, "Apagar", self.delete_dialog, style="Bg.TButton")
        self.delete_btn.pack(side="left", padx=(self.px(8), 0))
        self.post_gallery_btn = self.button(base, "Preparar para postar",
                                            lambda: self.post_menu(self.post_gallery_btn, self.gallery_selected()),
                                            style="Bg.TButton")
        self.post_gallery_btn.pack(side="left", padx=(self.px(8), 0))
        self.post_text_btn = self.button(base, "Legenda do post", lambda: self.post_caption(self.gallery_selected()), style="Bg.TButton")
        self.post_text_btn.pack(side="left", padx=(self.px(8), 0))
        check = self.button(base, "Conferir antes de postar", lambda: self.open_postcheck(self.gallery_selected()),
                            style="Bg.Ghost.TButton")
        check.pack(side="left", padx=(self.px(8), 0))
        self.before_after_btn = self.button(more, "Antes e depois",
                                            lambda: reels_before_after.show(self, self.gallery_selected()), style="Bg.TButton")
        self.before_after_btn.pack(side="left", padx=(0, self.px(8)), before=self.cover_btn)
        for button, name, color in ((self.watch_btn, "play", "ON_ACCENT"), (self.sticker_gallery_btn, "sticker", "TEXT"),
                                    (self.before_after_btn, "compare", "TEXT"),
                                    (self.post_gallery_btn, "share", "TEXT"), (check, "check", "TEXT"),
                                    (self.cover_btn, "picture", "TEXT"), (self.rename_btn, "rename", "TEXT"),
                                    (self.delete_btn, "delete", "TEXT")):
            theme.iconed(button, name, color, 13)
        self.gallery_note = tk.StringVar(master=self.window)
        self.flow(more, variable=self.gallery_note, bg=theme.BG).pack(side="left", fill="x", expand=True,
                                                                      padx=(self.px(14), 0))

        self.gallery_scroll = theme.ScrollPage(page)
        self.gallery_scroll.pack(fill="both", expand=True)
        self.gallery_grid = tk.Frame(self.gallery_scroll.inner, bg=theme.BG)
        self.gallery_grid.pack(fill="both", expand=True, padx=side - self.px(8), pady=self.px(0))
        self.gallery_grid.bind("<Configure>", lambda _event: self.place_gallery())
        self.gallery_grid.bind("<<ReelsTheme>>", lambda _event: self.paint_gallery())
        self.gallery_empty = tk.Frame(self.gallery_grid, bg=theme.BG)
        mark = tk.Label(self.gallery_empty, bg=theme.BG, borderwidth=0)
        picture = theme.icon(mark, "library", "MUTED", 40)
        if picture is not None:
            mark.configure(image=picture)
            mark.pack(pady=(0, self.px(10)))
        self.label(self.gallery_empty, "Nenhum Reel pronto ainda.", size=12, bg=theme.BG, bold=True).pack()
        self.label(self.gallery_empty, "Quando você criar um vídeo, ele aparece aqui.", color=theme.MUTED,
                   bg=theme.BG).pack(pady=(self.px(4), self.px(12)))
        create = self.button(self.gallery_empty, "Criar um Reel", lambda: self.show_page("edit"),
                             style="Bg.Primary.TButton")
        create.pack()
        theme.iconed(create, "add", "ON_ACCENT")
        self.gallery_choice = tk.StringVar(master=self.window)
        self.gallery_files: list[tuple[Path, float]] = []
        self.gallery_cards: list = []
        self.gallery_columns = 0

    def gallery_selected(self) -> Path | None:
        chosen = self.gallery_choice.get()
        return next((path for path, _ in self.gallery_files if str(path) == chosen), None)

    def refresh_gallery(self) -> None:
        files = []
        for path in reels_places.ready(self.root):
            try:
                files.append((path, path.stat().st_mtime))
            except OSError:
                pass
        files.sort(key=lambda item: item[1], reverse=True)
        for card in self.gallery_cards:
            card.master.destroy()
        self.gallery_files, self.gallery_cards = files, []
        for index, (path, _) in enumerate(files):
            cell = tk.Frame(self.gallery_grid, bg=theme.BG)
            card = ttk.Radiobutton(cell, value=str(path), variable=self.gallery_choice,
                                   style="Reel.TRadiobutton", compound="top", command=self.sync_gallery)
            card.bind("<Double-1>", lambda _event, target=path: self.video_preview(target))
            card.bind("<Return>", lambda _event, target=path: (self.gallery_choice.set(str(target)),
                                                                self.sync_gallery(),
                                                                self.video_preview(target), "break")[-1])
            card.bind("<F2>", lambda _event, target=path: (self.gallery_choice.set(str(target)),
                                                           self.sync_gallery(), self.rename_dialog(), "break")[-1])
            card.bind("<Delete>", lambda _event, target=path: (self.gallery_choice.set(str(target)),
                                                               self.sync_gallery(), self.delete_dialog(), "break")[-1])
            for key, step in (("<Left>", -1), ("<Right>", 1), ("<Up>", "up"), ("<Down>", "down")):
                card.bind(key, lambda _event, at=index, move=step: self.gallery_step(at, move))
            card.pack(fill="x")
            compare = self.button(cell, "Comparar", lambda target=path: self.open_comparison(target),
                                  style="Bg.Ghost.TButton")
            compare.pack(fill="x", pady=(self.px(4), 0))
            theme.tooltip(compare, "Comparar com a referência")
            self.gallery_cards.append(card)
        if self.gallery_selected() is None:
            self.gallery_choice.set(str(files[0][0]) if files else "")
        self.gallery_count.set("" if not files else "1 vídeo" if len(files) == 1
                               else f"{len(files)} vídeos, o mais novo primeiro")
        self.paint_gallery()
        self.gallery_columns = 0
        self.place_gallery()
        self.sync_gallery()

    def paint_gallery(self) -> None:
        size = (self.px(132), self.px(214))
        for card, (path, changed) in zip(self.gallery_cards, self.gallery_files):
            found = self.thumbnails.get(path, self.tools)
            image, duration = found if found else (None, None)
            card.picture = thumbnail_picture(self.window, image, *size)
            name = shown_name(path)
            when = datetime.fromtimestamp(changed).strftime("%d/%m %H:%M")
            details = f"{when} · {clock(duration)}" if duration else when
            card.configure(image=card.picture, text=f"{elide(self.list_font, name, size[0])}\n{details}")

    def place_gallery(self) -> None:
        width = self.gallery_grid.winfo_width()
        columns = max(1, width // self.px(168)) if width > 1 else 5
        if not self.gallery_cards:
            self.gallery_empty.grid(row=0, column=0, sticky="nsew", pady=self.px(60))
            self.gallery_grid.grid_columnconfigure(0, weight=1)
            return
        self.gallery_empty.grid_remove()
        self.gallery_grid.grid_columnconfigure(0, weight=0)
        if columns == self.gallery_columns:
            return
        self.gallery_columns = columns
        for index, card in enumerate(self.gallery_cards):
            card.master.grid(row=index // columns, column=index % columns, padx=self.px(8), pady=self.px(8),
                             sticky="nw")

    def gallery_step(self, index: int, move) -> str:
        step = {"up": -self.gallery_columns, "down": self.gallery_columns}.get(move, move)
        target = index + step
        if 0 <= target < len(self.gallery_cards):
            self.gallery_cards[target].focus_set()
            self.gallery_cards[target].invoke()
        return "break"

    def sync_gallery(self) -> None:
        path = self.gallery_selected()
        self.enabled(self.watch_btn, path is not None)
        self.enabled(self.cover_btn, path is not None)
        self.enabled(self.before_after_btn, path is not None)
        self.enabled(self.post_gallery_btn, path is not None)
        self.enabled(self.rename_btn, path is not None)
        self.enabled(self.delete_btn, path is not None)
        self.enabled(self.sticker_gallery_btn, path is not None)
        self.enabled(self.post_text_btn, path is not None)
        self.gallery_note.set(path.name if path else "")

    def rename_dialog(self) -> None:
        path = self.gallery_selected()
        if path is None:
            return
        dialog = reels_sheet.Sheet(self.window)
        theme.window(dialog, "Mudar nome")
        dialog.transient(self.window)
        dialog.resizable(False, False)
        panel = tk.Frame(dialog, bg=theme.BG)
        panel.pack(padx=self.px(20), pady=self.px(16))
        self.label(panel, "Novo nome do vídeo", size=12, bg=theme.BG, bold=True).pack(anchor="w")
        name = tk.StringVar(master=dialog, value=shown_name(path))
        entry = ttk.Entry(panel, textvariable=name, width=44)
        entry.pack(fill="x", pady=(self.px(10), 0))
        note = tk.StringVar(master=dialog,
                            value=self.draft_warning(path) or "As capas salvas deste vídeo mudam de nome junto.")
        line = self.flow(panel, variable=note, bg=theme.BG)
        line.configure(height=2, anchor="nw")
        line.pack(fill="x", pady=(self.px(8), 0))
        actions = tk.Frame(panel, bg=theme.BG)
        actions.pack(fill="x", pady=(self.px(10), 0))

        def save(_event=None) -> str:
            try:
                self.rename_reel(path, name.get())
            except PermissionError:
                note.set("Este vídeo está aberto em algum lugar. Feche a prévia ou o player e tente de novo.")
            except (OSError, ValueError) as exc:
                note.set(str(exc) if isinstance(exc, (ValueError, FileExistsError))
                         else "Não consegui mudar o nome. Atualize a lista e tente de novo.")
            else:
                dialog.destroy()
            return "break"

        self.button(actions, "Salvar nome", save, style="Bg.Primary.TButton").pack(side="right")
        self.button(actions, "Cancelar", dialog.destroy, style="Bg.TButton").pack(side="left")
        entry.bind("<Return>", save)
        dialog.bind("<Escape>", lambda _event: dialog.destroy())
        entry.select_range(0, "end")
        entry.focus_set()

    def in_use(self, path: Path) -> None:
        """Avisa quando outra parte do app está com o vídeo aberto."""
        panel = self.compare_panel
        if panel is not None and panel.alive() and path in (panel.result, panel.adjusted):
            raise ValueError("Este vídeo está aberto em Comparar. Feche aquela janela e tente de novo.")
        if self.cutter is not None and self.cutter.uses(path):
            raise ValueError("Este vídeo está aberto na aba Cortar vídeo. Troque de vídeo lá e tente de novo.")
        window = self.sticker_window
        if window is not None and window.alive() and window.source == path:
            raise ValueError("Este vídeo está aberto em Figurinhas. Feche aquela janela e tente de novo.")

    def draft_warning(self, path: Path) -> str:
        """Uma frase quando o vídeo faz parte de um trabalho pela metade; vazio se não."""
        from reels_home import cuts_using

        if cuts_using(self.root, path):
            return "Atenção: há um corte guardado com este vídeo, que vai deixar de abrir."
        if path in self.parts:
            return "Atenção: este vídeo está no Reel que você está montando."
        return ""

    def delete_dialog(self) -> None:
        path = self.gallery_selected()
        if path is None:
            return
        try:
            self.in_use(path)
            if not messagebox.askyesno("Apagar vídeo", f"Apagar “{shown_name(path)}”?\n\n"
                                       "Ele vai para a Lixeira do Windows. Dá para recuperar por lá."
                                       + (f"\n\n{warning}" if (warning := self.draft_warning(path)) else ""),
                                       default="no", parent=self.window):
                return
            self.delete_reel(path)
        except (OSError, ValueError) as exc:
            messagebox.showinfo("Apagar vídeo", str(exc), parent=self.window)

    def delete_reel(self, path: Path) -> None:
        self.in_use(path)
        reels_names.recycle(path)
        self.references.pop(path, None)
        if path in self.parts:
            self.parts.remove(path)
            self.trims.pop(path, None)
            self.visual_parts.discard(path)
            reels_draft.forget_steps(self)
            self.refresh_list()
        if self.compare_pair and self.compare_pair[1] == path:
            self.compare_pair = None
        if self.result == path:
            self.result = None
        self.gallery_choice.set("")
        self.refresh_gallery()
        self.gallery_note.set("Vídeo mandado para a Lixeira.")
        self.sync()

    def open_stickers(self, video: Path | None) -> None:
        if video is None or not video.is_file() or self.busy:
            return
        window = self.sticker_window
        if window is not None and window.alive():
            window.window.lift()
            return
        from reels_sticker_window import StickerWindow

        try:
            self.sticker_window = StickerWindow(self, video)
        except (OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError):
            self.history.append(traceback.format_exc())
            messagebox.showinfo("Figurinhas", "Não consegui abrir este vídeo.", parent=self.window)

    def stickers_saved(self, path: Path) -> None:
        self.gallery_choice.set(str(path))
        if not self.parts and not self.busy:
            self.result = path
        if self.pages["gallery"].winfo_manager():
            self.refresh_gallery()
        self.sync()

    def rename_reel(self, path: Path, name: str) -> Path:
        """Troca o nome do vídeo e avisa as partes do app que estavam com o nome antigo."""
        name = project_name(name)
        if name == shown_name(path):
            return path
        self.in_use(path)
        new = reels_names.rename(path, name)
        if path in self.parts:  # o Reel em montagem segue o nome novo
            self.parts[self.parts.index(path)] = new
            if path in self.trims:
                self.trims[new] = self.trims.pop(path)
            if path in self.visual_parts:
                self.visual_parts.symmetric_difference_update({path, new})
            reels_draft.forget_steps(self)
            self.refresh_list()
        if path in self.references:
            self.references[new] = self.references.pop(path)
        if self.result == path:
            self.result = new
        self.gallery_choice.set(str(new))
        self.refresh_gallery()
        self.gallery_note.set(f"Nome novo: {name}")
        return new

    def cover_dialog(self, path: Path | None = None) -> None:
        path = path or self.gallery_selected()
        if path is None:
            return
        from PIL import Image
        from reels_preview import media_info, save_cover, video_frame

        tools = self.tools
        dialog = reels_sheet.Sheet(self.window)
        theme.window(dialog, "Fazer capa")
        dialog.transient(self.window)
        dialog.resizable(False, False)
        panel = tk.Frame(dialog, bg=theme.BG)
        panel.pack(padx=self.px(16), pady=self.px(14))
        self.label(panel, "Escolha o quadro da capa", size=12, bg=theme.BG, bold=True).pack(anchor="w")
        height = max(self.px(220), min(self.px(520), dialog.winfo_screenheight() - self.px(300)))
        width = max(self.px(340), height * 9 // 16)
        canvas = tk.Canvas(panel, width=width, height=height, bg="black", highlightthickness=0)
        canvas.pack(pady=self.px(10))
        item = canvas.create_image(width // 2, height // 2)
        moment = tk.DoubleVar(master=dialog, value=0.0)
        slider = ttk.Scale(panel, from_=0, to=1, variable=moment, takefocus=True, state="disabled")
        slider.pack(fill="x")
        theme.seek_bar(slider)
        info = tk.StringVar(master=dialog, value="Abrindo o vídeo…")
        note = self.flow(panel, variable=info, bg=theme.BG)
        note.configure(height=2, anchor="nw")
        note.pack(fill="x", pady=(self.px(6), 0))
        actions = tk.Frame(panel, bg=theme.BG)
        actions.pack(fill="x", pady=(self.px(10), 0))
        results = Queue()
        state = {"busy": False, "shown": None, "duration": None, "video": None, "saving": False}

        def run(kind, work) -> None:
            def target() -> None:
                try:
                    results.put((kind, work()))
                except Exception as exc:
                    results.put(("error", " ".join(str(exc).split())[:200]))
            Thread(target=target, daemon=kind != "saved").start()

        def save() -> None:
            if state["saving"] or state["duration"] is None:
                return
            seconds, video = moment.get(), state["video"]
            width, height = int(video.get("width") or 0), int(video.get("height") or 0)
            turned = next((side.get("rotation") for side in video.get("side_data_list", []) if "rotation" in side), 0)
            if int(turned or 0) % 180:
                width, height = height, width

            def go(kind: str, quality: int, edge: int | None) -> None:
                state["saving"] = True
                self.enabled(save_button, False)
                info.set("Salvando a capa…")
                run("saved", lambda: save_cover(path, tools, seconds, kind, quality, edge))

            reels_export.ask_cover(self, dialog, width, height, go)

        def decorate() -> None:
            if state["saving"] or state["duration"] is None:
                return
            state["saving"] = True
            self.enabled(save_button, False)
            self.enabled(edit_button, False)
            info.set("Abrindo o quadro em Editar foto…")
            seconds, video = moment.get(), state["video"]
            (self.root / "Temp").mkdir(exist_ok=True)

            def take():
                folder = Path(tempfile.mkdtemp(prefix="capa_", dir=self.root / "Temp"))
                target = folder / f"{shown_name(path)} capa.png"
                video_frame(path, tools, seconds, video).save(target)
                return target

            run("taken", take)

        edit_button = self.button(actions, "Enfeitar em Editar foto", decorate, style="Bg.Primary.TButton")
        edit_button.pack(side="right")
        save_button = self.button(actions, "Salvar assim", save, style="Bg.TButton")
        save_button.pack(side="right", padx=(0, self.px(8)))
        self.enabled(save_button, False)
        self.enabled(edit_button, False)
        self.button(actions, "Fechar", dialog.destroy, style="Bg.TButton").pack(side="left")

        def describe() -> None:
            info.set(f"Momento {mark_text(moment.get())} de {mark_text(state['duration'])}. "
                     "Arraste a barra ou use as setas.")

        def poll() -> None:
            if not dialog.winfo_exists():
                return
            try:
                kind, value = results.get_nowait()
            except Empty:
                kind = value = None
            if kind == "info":
                state["duration"], state["video"] = value
                state["busy"] = False
                slider.configure(to=max(0.0, value[0] - 0.05), state="normal")
                moment.set(min(1.0, value[0] / 3))
                self.enabled(save_button, True)
                self.enabled(edit_button, True)
                slider.focus_set()
                describe()
            elif kind == "frame":
                state["busy"] = False
                canvas.picture = theme.photo(dialog, value)
                canvas.itemconfigure(item, image=canvas.picture)
                if not state["saving"]:
                    describe()
            elif kind == "taken":
                dialog.destroy()
                self.show_page("photo")
                self.photo_page.open_photo(value)
                return
            elif kind == "saved":
                state["saving"] = False
                self.enabled(save_button, True)
                info.set(f"Capa salva: {value.name}")
                self.gallery_note.set(f"Capa salva ao lado do vídeo: {value.name}")
            elif kind == "error":
                state["busy"] = state["saving"] = False
                info.set(f"Erro: {value or 'não consegui ler esse vídeo.'}")
            wanted = round(moment.get(), 2)
            if state["duration"] is not None and not state["busy"] and wanted != state["shown"]:
                state["busy"], state["shown"] = True, wanted
                video = state["video"]

                def frame(at=wanted):
                    image = video_frame(path, tools, at, video, max_side=max(width, height))
                    image.thumbnail((width, height), Image.LANCZOS)
                    return image

                run("frame", frame)
            dialog.after(60, poll)

        slider.bind("<Left>", lambda _event: (moment.set(max(0.0, moment.get() - 0.1)), "break")[1])
        slider.bind("<Right>", lambda _event: (moment.set(min(float(slider.cget("to")), moment.get() + 0.1)),
                                               "break")[1])
        dialog.bind("<Escape>", lambda _event: dialog.destroy())
        state["busy"] = True
        run("info", lambda: media_info(path, tools))
        theme.fit(dialog, parent=self.window)
        poll()

    def open_calendar(self, video: Path | None = None) -> None:
        from reels_calendar_window import open_calendar

        open_calendar(self, video)

    def post_caption(self, file: Path | None) -> None:
        import reels_post_window
        reels_post_window.show(self, file)

    def post_menu(self, button, video: Path | None) -> None:
        """Lista de onde postar, um submenu por rede."""
        if video is None:
            return
        look = dict(tearoff=False, font=theme.BODY, background=theme.CARD, foreground=theme.TEXT, borderwidth=0,
                    activebackground=theme.ACCENT, activeforeground=theme.ON_ACCENT)
        old = getattr(self, "post_choices", None)
        if old is not None:
            old.destroy()
        menu = self.post_choices = tk.Menu(self.window, **look)
        menu.add_command(label="Pôr no calendário…", command=lambda: self.open_calendar(video))
        menu.add_separator()
        favorite = reels_prefs.get(self.root, "formato")
        if favorite in reels_formats.titles("v"):
            menu.add_command(label=f"★ {favorite}", command=lambda: self.prepare_post(video, favorite))
            menu.add_separator()
        menu.add_command(label="Legenda do post…", command=lambda: self.post_caption(video))
        menu.add_separator()
        places: dict[str, tk.Menu] = {}
        for title in reels_formats.titles("v"):
            place = reels_formats.POSTS[title].place
            if place not in places:
                places[place] = tk.Menu(menu, **look)
                menu.add_cascade(label=place, menu=places[place])
            places[place].add_command(label=reels_formats.POSTS[title].name,
                                      command=lambda chosen=title: self.prepare_post(video, chosen))
        menu.tk_popup(button.winfo_rootx(), button.winfo_rooty() + button.winfo_height())

    def prepare_post(self, video: Path, title: str) -> None:
        """Se o vídeo já serve, só abre a pasta; senão leva para Cortar vídeo com o formato escolhido."""
        import reels_cut

        post = reels_formats.POSTS[title]
        try:
            facts = reels_cut._facts(self.root, video)
        except Exception:
            self.history.append(traceback.format_exc())
            messagebox.showinfo("Preparar para postar", "Não consegui abrir esse vídeo. Ele ainda está na pasta?",
                                parent=self.window)
            return
        width, height = facts["video"].get("width") or 0, facts["video"].get("height") or 0
        fits = width >= post.width and width * post.height == height * post.width  # 4K também serve
        long = bool(post.seconds) and facts["seconds"] > post.seconds + .5
        if long:  # precisa dividir em partes, e isso é em Cortar vídeo
            self.post_in_cut(video, title)
            return
        reels_export.ask_post(self, video, title, width, height, fits, lambda: self.post_in_cut(video, title))

    def post_in_cut(self, video: Path, title: str) -> None:
        """Leva para Cortar vídeo já com o formato da rede escolhido."""
        self.show_page("cut")
        cutter = self.cutter
        if cutter.job is not None:
            messagebox.showinfo("Preparar para postar", "Espere o Cortar vídeo terminar e tente de novo.",
                                parent=self.window)
            return
        cutter.open_video(video)
        if cutter.job != "open":
            return  # a pessoa preferiu ficar com o corte que ainda não salvou

        def opened(tries=300) -> None:
            # pick_post só vale com a prévia já carregada (é quando aparecem os pedaços).
            loading = cutter.source == video and cutter.player is not None and not cutter.pieces
            if cutter.job == "open" or (loading and tries):
                self.window.after(100, opened, tries - 1)
                return
            if cutter.source != video:
                return  # não abriu: a própria aba já mostra o motivo
            pick = getattr(cutter, "pick_post", None)
            if pick is not None:
                pick(title)
            else:  # versão da aba sem a escolha automática
                cutter.status.set(f"Para {title}, escolha o formato em Ajustes e clique em Salvar.")

        self.window.after(100, opened)

    def open(self, path: Path | None) -> None:
        if path is None:
            return
        try:
            os.startfile(str(path))
        except OSError:
            messagebox.showinfo("Abrir arquivo", f"Não consegui abrir {path.name}. Confira se ele ainda existe.", parent=self.window)

    def resolve_project_name(self) -> str:
        title = self.project_title.get()
        if title.strip():
            return project_name(title)
        if self.staged is not None:
            return project_name(self.staged.name)
        return automatic_project_name(self.root)

    def ask_start(self) -> None:
        """Pergunta como salvar antes de criar; se não der para começar, ``start`` explica por quê."""
        self.reload_filters()
        if self.busy or not self.parts or self.preparing:
            self.start()
            return
        reels_export.ask_reel(self, self.start)

    def start(self) -> None:
        if self.busy or not self.parts:
            return
        if self.preparing:
            self.show_status("Ainda baixando a foto. Espere um instante e clique de novo." if self.photo_ticket else
                             "Preparando a gravação… Espere um instante e clique de novo.")
            return
        if not self.accept_edit_reference_link():
            self.edit_reference_entry.focus_set()
            return
        reference = self.downloaded_reference if isinstance(self.edit_reference, str) else self.edit_reference
        if isinstance(self.edit_reference, str) and reference is None:
            self.show_status("Aguarde a referência baixar. Se houver um erro, cole o link de novo.")
            return
        try:
            name = self.resolve_project_name()
        except ValueError as exc:
            self.show_status(str(exc), error=True)
            self.title_entry.focus_set()
            return
        with_speech = self.mode.get() == "fala"
        beat_sync = self.beat_sync.get() and not with_speech and self.music is not None and len(self.parts) > 1
        project = Project(name, tuple(self.parts), with_speech, self.music, self.staged,
                          tuple((part, *self.trims[part]) for part in self.parts if part in self.trims),
                          with_speech and self.normalize.get(), self.framing.get(),
                          with_speech and self.highlight.get(), self.music_level.get(), beat_sync,
                          reduce_noise=with_speech and self.reduce_noise.get(), edit_reference=reference,
                          visual_parts=tuple(part for part in self.parts if part in self.visual_parts),
                          resolution=self.export_quality.get(), match_caption_style=self.match_caption_style.get(),
                          match_look=self.match_look.get(), review_captions=with_speech and self.review_captions.get(),
                          opening_caption=self.opening_caption, caption_options=self.caption_options,
                          color_filter=self.color_filter.get(),
                          transition=TRANSITION_CHOICES.get(self.transition.get(), "auto"),
                          small=self.save_small, quality=self.save_quality, post=self.post_choice.get())
        self.pending_reference = self.video_reference(reference)
        if (isinstance(reference, Path) and reference.suffix.casefold() in VIDEO_SUFFIXES
                and len(project.parts) == 1 and project.parts[0].suffix.casefold() in PHOTO_SUFFIXES
                and project.ready is None and not project.trims and project.music is None
                and project.framing in ("auto", "cover")):
            self.start_photo_reaction(reference, automatic_project=project)
            return
        self.history.clear()
        self.busy = True
        self.sync()
        self.begin_edit_progress("Preparando os arquivos…", with_speech=with_speech,
                                 analyze=reference is not None,
                                 caption=bool(with_speech and project.match_caption_style and isinstance(reference, Path)
                                              and reference.suffix.casefold() in VIDEO_SUFFIXES))
        Thread(target=edit, args=(self.root, project, self.events), daemon=True).start()

    def poll(self) -> None:
        history_count = len(self.history)
        progress_changed = False
        if self.thumbnails.drain():
            self.name_parts()
            self.paint_stage()
            self.paint_gallery()
            self.home.paint()
        while True:
            try:
                kind, value = self.events.get_nowait()
            except Empty:
                break
            if kind == "log":
                self.history.append(value)
            elif kind in {"reference_progress", "reference_ready", "reference_error"}:
                ticket, result = value
                if ticket is not self.reference_ticket:
                    continue
                if kind == "reference_progress":
                    self.show_status(result)
                    continue
                self.reference_ticket = None
                if kind == "reference_ready":
                    self.downloaded_reference = result
                    self.show_status("Referência pronta. Adicione suas mídias ou use Cenas de apoio → Foto + reação.")
                else:
                    self.reference_download_error = True
                    self.history.append(str(result))
                    self.show_status("O download falhou. Cole o link de novo ou escolha o vídeo salvo.", error=True)
                self.sync()
            elif kind == "status":
                self.show_status(value)
                self.live.update(text=value)
            elif kind == "edit_progress" and self.edit_progress is not None:
                phase, fraction, status = value
                self.edit_progress.update(phase, fraction)
                progress_changed = True
                self.live.update(phase, status)
                if status:
                    self.show_status(status)
            elif kind == "edit_duration" and self.edit_progress is not None:
                self.edit_progress.set_duration(value)
                progress_changed = True
            elif kind in {"ideas_progress", "ideas_done", "ideas_error", "ideas_link", "ideas_alone"}:
                self.ideas.event(kind, value)
            elif kind == "preparing":
                self.preparing.add(value)
                self.show_status("Preparando a gravação…")
            elif kind == "prepare_failed":
                self.show_status(value, error=True)
            elif kind == "photo_link":
                ticket, result = value
                self.preparing.discard(ticket)
                self.photo_ticket = None
                if isinstance(result, str):
                    self.show_status(result, error=True)
                else:
                    before = 0 if self.staged is not None else len(self.parts)
                    self.add_paths([str(path) for path in result])
                    added = len(self.parts) - before
                    self.photo_link.set("")
                    self.show_status("Essa foto já está na lista." if added < 1 else "Foto adicionada." if added == 1 else
                                     f"{added} fotos adicionadas. Remova as que não quiser usar.")
                self.sync()
            elif kind == "prepared":
                original, made = value
                if original is not None and original in self.parts:
                    reels_draft.forget_steps(self)
                    self.parts[self.parts.index(original)] = made
                    self.trims.pop(original, None)
                    self.refresh_list()
                elif original is None and not self.busy:
                    self.add_paths([str(made)])
            elif kind == "prepare_end":
                self.preparing.discard(value)
                if not self.preparing and self.status.get() == "Preparando a gravação…":
                    self.show_status("Gravação pronta. Depois clique em Criar meu Reel.")
                self.sync()
            elif kind == "caption_review":
                self.review_captions_window(value)
            elif kind == "live_folder":
                self.live.watch(value)
            elif kind == "live_total":
                self.live.total = value
            elif kind == "staged":
                self.staged = value
                if not self.project_title.get().strip():
                    self.project_title.set(value.name)
            elif kind in {"stem_done", "stem_error"}:
                self.busy = False
                self.progress.stop()
                self.progress.configure(mode="determinate", value=0)
                self.sync()
                if kind == "stem_error":
                    self.show_status(f"Não consegui separar o áudio. {value}", error=True)
                elif self.use_music(value):
                    self.show_status("Instrumental selecionado para o Reel. Arquivos salvos na pasta Trilhas.")
            elif kind in {"done", "warning", "error"}:
                self.busy = False
                self.finish_edit_progress(kind != "error")
                if kind == "error":
                    self.show_status(value, error=True)
                else:
                    self.result, note = (value, "Vídeo pronto! Clique em Ver vídeo pronto.") if isinstance(value, Path) else value
                    if self.pending_reference is not None:
                        self.compare_pair = (self.pending_reference, self.result)
                        self.references[self.result] = self.pending_reference
                        self.pending_reference = None
                    self.parts.clear()
                    self.trims.clear()
                    self.visual_parts.clear()
                    self.staged = None
                    self.music = None
                    self.project_title.set("")
                    self.opening_caption = ""
                    self.default_look()
                    reels_draft.forget_steps(self)
                    self.refresh_list()
                    self.hint.set("Adicione outros vídeos quando quiser começar uma nova edição.")
                    self.show_status(note, error=(kind == "warning"))
                    if self.pages["gallery"].winfo_manager():
                        self.refresh_gallery()
                    self.after_ready()
                self.sync()
        if monotonic() >= self.draft_check:
            self.draft_check = monotonic() + 1
            reels_draft.keep(self)
        if len(self.history) != history_count:
            self.refresh_details()
        if self.edit_progress is not None and (progress_changed or monotonic() >= self.next_progress_refresh):
            self.refresh_edit_progress()
        self.window.after(85, self.poll)

    def details(self) -> None:
        if self.details_panel is not None and self.details_panel.winfo_exists():
            self.details_panel.lift()
            return
        dialog = self.details_panel = reels_sheet.Sheet(self.window)
        theme.window(dialog, "Detalhes da edição")
        dialog.transient(self.window)
        close = self.button(dialog, "Fechar", dialog.destroy, style="Bg.TButton")
        close.pack(side="bottom", anchor="e", padx=self.px(14), pady=(0, self.px(12)))
        content = tk.Frame(dialog, bg=theme.BG)
        content.pack(fill="both", expand=True, padx=self.px(14), pady=self.px(12))
        text = self.details_text = tk.Text(content, wrap="word", width=1, height=1)
        theme.text_widget(text)
        text.configure(padx=self.px(12), pady=self.px(12))
        scrollbar = ttk.Scrollbar(content, command=text.yview)
        scrollbar.pack(side="right", fill="y", padx=(self.px(4), 0))
        text.configure(yscrollcommand=theme.autoscroll(scrollbar, text))
        text.pack(fill="both", expand=True)
        dialog.bind("<Escape>", lambda _event: dialog.destroy())
        theme.fit(dialog, 690, 420, parent=self.window)
        self.refresh_details()
        close.focus_set()

    def refresh_details(self) -> None:
        text = self.details_text
        if text is None or not text.winfo_exists():
            return
        scrolled_to_end = text.yview()[1] >= 0.99
        start = text.yview()[0]
        text.configure(state="normal")
        text.delete("1.0", tk.END)
        text.insert("1.0", "\n".join(self.history[-250:]) or "Os detalhes aparecem quando uma edição é executada.")
        text.configure(state="disabled")
        text.yview_moveto(1.0 if scrolled_to_end else start)

    def show_update(self, info: dict) -> None:
        """Cartão no canto avisando da versão nova. Some em "Depois" e volta na próxima vez que abrir."""
        if self.update_box is not None:
            self.update_box.destroy()
        px = self.px
        self.update_box = theme.Card(self.window, padx=14, pady=12)
        body = self.update_box.body
        self.label(body, f"Saiu a versão {info['version']}", bold=True).pack(anchor="w")
        self.label(body, "Não precisa desinstalar nada.", color=theme.MUTED).pack(anchor="w", pady=(px(2), px(8)))
        row = tk.Frame(body, bg=theme.CARD)
        row.pack(fill="x")
        text = tk.StringVar(master=self.window, value="Atualizar")
        self.button(row, "Depois", self.hide_update, style="Compact.TButton").pack(side="right")

        def start() -> None:
            if self.busy:
                messagebox.showinfo("Atualização", "Espere a edição terminar para atualizar.", parent=self.window)
            else:
                self.updates.start(text.set, self.close)

        ttk.Button(row, textvariable=text, style="Primary.TButton", command=start).pack(side="right", padx=(0, px(8)))
        self.update_box.place(relx=1, rely=1, x=-px(16), y=-px(16), anchor="se")
        self.update_box.lift()

    def hide_update(self) -> None:
        if self.update_box is not None and not self.updates.working:
            self.update_box.destroy()
            self.update_box = None

    def close(self) -> None:
        if self.busy:
            messagebox.showinfo("Edição em andamento", "Espere a edição terminar antes de fechar. Você pode minimizar a janela.",
                                parent=self.window)
            return
        if self.cutter is not None and not self.cutter.may_close():
            return  # há cortes não salvos ou um arquivo sendo gravado
        if self.photo_page is not None and not self.photo_page.may_close():
            return
        stickers = self.sticker_window
        if stickers is not None and stickers.alive():
            stickers.window.lift()
            stickers.close()
            if stickers.alive():
                return
        panel = self.compare_panel
        if panel is not None and panel.alive() and panel.job == "correct":
            panel.window.lift()
            messagebox.showinfo("Ajuste em andamento", "Espere a cópia ajustada terminar antes de fechar o app. "
                                "Você pode minimizar a janela.", parent=panel.window)
            return
        if (self.reference_panel is not None and self.reference_panel.winfo_exists()
                and getattr(self.reference_panel, "reference_running", False)):
            self.reference_panel.lift()
            messagebox.showinfo("Roteiro em andamento", "Espere o roteiro terminar antes de fechar o app. Você pode minimizar a janela.",
                                parent=self.reference_panel)
            return
        if panel is not None and panel.alive():
            panel.close()
        reels_draft.keep(self)
        if self.cutter is not None:
            self.cutter.release()
        if self.photo_page is not None:
            self.photo_page.release()
        for folder in self.temp_folders:
            shutil.rmtree(folder, ignore_errors=True)
        self.window.destroy()


def reopen(name: str) -> None:
    """Abre de novo depois de atualizar."""
    exe = ROOT / name
    subprocess.Popen([str(exe)] if exe.is_file() else [sys.executable, str(Path(__file__).resolve())], cwd=str(ROOT))


def main() -> None:
    if sys.platform == "win32":
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass
        try:
            # Sem isso a barra de tarefas mostra o ícone do Python.
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ReelsStudio.Editor")
        except (AttributeError, OSError):
            pass
    window = tk.Tk()
    if reels_prefs.get(ROOT, "letras") == "grande":  # como aumentar a escala do Windows, só para o app
        window.tk.call("tk", "scaling", window.winfo_fpixels("1i") * 1.15 / 72)
    studio = Studio(window)
    if len(sys.argv) == 3 and sys.argv[1] == "--cortar":
        window.after(300, lambda: studio.cut_file(Path(sys.argv[2])))
    elif len(sys.argv) == 3 and sys.argv[1] == "--abrir" and Path(sys.argv[2]).is_file():
        import reels_dropped
        window.after(300, lambda: reels_dropped.open_sent(studio, Path(sys.argv[2]).resolve()))
    try:
        import reels_open
        reels_open.register(ROOT)
    except OSError:  # o Windows não deixou: o resto do programa funciona igual
        pass
    import reels_update
    studio.updates = reels_update.Updates(window, ROOT, studio.show_update, name="Reels Studio")
    window.mainloop()
    if studio.updates.reopen:
        reopen("Reels Studio.exe")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        (ROOT / "reels_app_erro.log").write_text(traceback.format_exc(), encoding="utf-8")
        messagebox.showerror("Reels Studio", "Não consegui abrir o aplicativo. Os detalhes estão em reels_app_erro.log.")
