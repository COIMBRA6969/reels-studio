"""Ajustes guardados em reels_ajustes.json: ler com valor padrão, gravar sem perder o resto. Sem tela."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import tempfile
import time
import traceback

FILE = "reels_ajustes.json"
TRANSITIONS = ("auto", "seca", "suave", "escurecer", "clarear", "deslizar", "zoom")
# nome: (padrão, valores aceitos; None = qualquer texto)
PREFS = {
    "transicao": ("auto", TRANSITIONS),   # transição dos vídeos novos
    "formato": ("", None),                # formato de postagem mais usado (título de reels_formats)
    "aviso_som": (False, (False, True)),
    "abrir_pronto": (False, (False, True)),
    "pasta_videos": ("", None),           # onde salvar; vazia = a pasta do app (reels_places)
    "pasta_fotos": ("", None),
    "pastas_antigas": ("", None),         # separadas por |
    "teclas": ("", None),                 # em JSON, só as trocadas (reels_keys)
    "destaque": ("vermelho", ("vermelho", "azul", "roxo", "rosa", "verde")),  # cor dos botões
    "copia_pasta": ("", None),            # pasta para uma cópia dos prontos; vazia = não copiar
    "modo_leve": ("auto", ("auto", "ligado", "desligado")),
    "foto_formato": ("jpg", ("jpg", "png")),  # antigo: agora a pergunta aparece ao salvar
    "salvar_como": ("", None),            # últimas respostas de reels_save_window, em JSON
    "letras": ("normal", ("normal", "grande")),
    "figurinha_tom": ("", ("", *(chr(code) for code in range(0x1F3FB, 0x1F400)))),
    "figurinhas_usadas": ("", None),
    "letras_usadas": ("", None),         # separadas por |
}
# Sobras do próprio app em Temp. Pasta com outro nome nunca é apagada.
LEFTOVERS = ("ajuste_", "apoio_", ".apoio_", "aovivo_", "capa_", "caption_", "commons_download_", "conferir_",
             "corte_", "denoise_", "edicao_", "estilo_legenda_", "figurinhas_", "filtro_", "foto_ia_", "foto_psd_",
             "foto_reacao_", "guardando_", "importar_", "instagram_", "leitura_legenda_", "narracao_", "previa_",
             "reel_", "replay_", "reels_conferir_", "reels_lado_", ".reels_ref_", "referencia_", "revisar_", "roteiro_",
             "social_", "stems_", "voz_")


def path(root) -> Path:
    folder = Path(root) / "Aplicativo"
    return (folder if folder.is_dir() else Path(root)) / FILE


def read_all(root) -> dict:
    try:
        data = json.loads(path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_all(root, data: dict) -> bool:
    """Grava por inteiro num arquivo ao lado e troca de uma vez."""
    target, partial = path(root), None
    try:
        with tempfile.NamedTemporaryFile("w", prefix=".ajustes_", suffix=".part", dir=target.parent, delete=False,
                                         encoding="utf-8") as output:
            partial = Path(output.name)
            json.dump(data, output, ensure_ascii=False)
        os.replace(partial, target)
        return True
    except OSError:
        if partial is not None:
            try:
                partial.unlink(missing_ok=True)
            except OSError:
                pass
        return False


def get(root, name: str):
    default, allowed = PREFS[name]
    value = read_all(root).get(name, default)
    if type(value) is not type(default) or (allowed is not None and value not in allowed):
        return default
    return value


def put(root, name: str, value) -> bool:
    default, allowed = PREFS[name]
    if type(value) is not type(default) or (allowed is not None and value not in allowed):
        raise ValueError(f"Valor inválido para {name}.")
    return write_all(root, {**read_all(root), name: value})


def weak_computer() -> bool:
    """Poucos núcleos ou pouca memória (menos de 6 GB)."""
    if (os.cpu_count() or 4) <= 4:
        return True
    if os.name != "nt":
        return False
    import ctypes

    total = ctypes.c_ulonglong()
    kernel = ctypes.windll.kernel32
    return bool(kernel.GetPhysicallyInstalledSystemMemory(ctypes.byref(total))) and total.value < 6 * 1024 ** 2


def light(root) -> bool:
    """A montagem deve usar menos o computador?"""
    mode = get(root, "modo_leve")
    return mode == "ligado" or (mode == "auto" and weak_computer())


def engine_environment(root, env: dict) -> None:
    """Avisa o motor para ceder a vez: metade dos núcleos e prioridade mais baixa."""
    if light(root):
        env["REELS_LEVE"] = "1"
        env["OMP_NUM_THREADS"] = str(max(1, (os.cpu_count() or 2) // 2))


def copy_ready(root, video) -> str | None:
    """Cópia do vídeo pronto na pasta escolhida. Devolve o aviso se não der; o original fica onde está."""
    folder = get(root, "copia_pasta")
    if not folder:
        return None
    video, folder, partial = Path(video), Path(folder), None
    try:
        if not folder.is_dir():
            return "A pasta da cópia não foi encontrada: o vídeo ficou só em Meus Reels."
        if folder.resolve() == video.parent.resolve():
            return None
        target, number = folder / video.name, 1
        while target.exists():
            number += 1
            target = folder / f"{video.stem} ({number}){video.suffix}"
        partial = target.with_name(target.name + ".part")
        shutil.copyfile(video, partial)
        os.replace(partial, target)
        return None
    except OSError:
        traceback.print_exc()
        try:
            if partial is not None:
                partial.unlink(missing_ok=True)
        except OSError:
            pass
        return "Não consegui guardar a cópia na pasta escolhida: o vídeo está em Meus Reels."


def size_of(*folders: Path) -> int:
    """Bytes ocupados. Atalhos para outras pastas não são seguidos."""
    total, pending = 0, list(folders)
    while pending:
        try:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    try:
                        info = entry.stat(follow_symlinks=False)
                        if getattr(info, "st_file_attributes", 0) & 0x400:  # atalho de pasta
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(entry.path)
                        else:
                            total += info.st_size
                    except OSError:
                        pass
        except OSError:
            pass
    return total


def readable(size: int) -> str:
    for unit, step in (("GB", 1024 ** 3), ("MB", 1024 ** 2), ("KB", 1024)):
        if size >= step:
            return f"{size / step:.1f} {unit}".replace(".", ",")
    return "vazio" if size == 0 else "menos de 1 KB"


def clean_temporary(root, minutes: float = 30) -> tuple[int, int]:
    """Apaga sobras antigas do app em Temp. Devolve (apagadas, deixadas).

    Fica o que foi mexido há pouco e o que está aberto: o Windows não deixa mudar o nome de uma
    pasta com arquivo em uso, e é esse o teste antes de apagar.
    """
    removed = kept = 0
    temp = Path(root) / "Temp"
    try:
        entries = list(os.scandir(temp))
    except OSError:
        return 0, 0
    limit = time.time() - minutes * 60
    for entry in entries:
        try:
            info = entry.stat(follow_symlinks=False)
            if not entry.name.startswith(LEFTOVERS) or getattr(info, "st_file_attributes", 0) & 0x400:
                continue
            target = Path(entry.path)
            newest = info.st_mtime
            if entry.is_dir(follow_symlinks=False):
                for inner, _dirs, files in os.walk(target):
                    newest = max([newest, *(os.path.getmtime(os.path.join(inner, name)) for name in files)])
            if newest > limit:
                kept += 1
                continue
            doomed = temp / f"apagar_{entry.name}"
            os.rename(target, doomed)
            if doomed.is_dir():
                shutil.rmtree(doomed)
            else:
                doomed.unlink()
            removed += 1
        except OSError:
            kept += 1
    return removed, kept


def check_up(root) -> list[tuple[bool, str]]:
    """Confere o que o app precisa. Nada é baixado nem enviado."""
    import subprocess

    root, found = Path(root), []

    def say(ok: bool, good: str, bad: str) -> None:
        found.append((ok, good if ok else bad))

    tools = []
    for name in ("ffmpeg.exe", "ffprobe.exe"):
        try:
            done = subprocess.run([str(root / "Ferramentas" / "ffmpeg" / name), "-version"], capture_output=True,
                                  timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            tools.append(done.returncode == 0)
        except (OSError, subprocess.SubprocessError):
            tools.append(False)
    say(all(tools), "Programa de vídeo (FFmpeg): funcionando.",
        "Programa de vídeo (FFmpeg) com problema: instale o Reels Studio de novo.")
    for file, label, loses in (
            ("small.pt", "Entender a fala", "não dá para fazer vídeo com fala nem legenda"),
            ("blaze_face_short_range.tflite", "Achar o rosto", "não dá para centralizar a pessoa"),
            ("foto/BiRefNet_lite.onnx", "Tirar o fundo da foto", "não dá para tirar o fundo"),
            ("foto/realesr-general-x4v3.onnx", "Melhorar a foto", "não dá para aumentar a qualidade da foto"),
            ("audio-separator/UVR-MDX-NET-Inst_HQ_3.onnx", "Separar voz e música", "não dá para separar o áudio"),
            ("roteiro/Qwen3VL-2B-Instruct-Q4_K_M.gguf", "Criar roteiro", "não dá para criar roteiro")):
        model = root / "Modelos" / file
        say(model.is_file() and model.stat().st_size > 0, f"{label}: pronto.",
            f"{label}: a IA baixa sozinha quando você criar o primeiro roteiro." if file.startswith("roteiro/") else
            f"{label}: falta um arquivo, {loses}.")
    fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    say(all((fonts / name).is_file() for name in ("arial.ttf", "seguiemj.ttf", "segoeui.ttf")),
        "Letras e emojis do Windows: certos.", "Falta uma letra do Windows: a legenda pode sair diferente.")
    try:
        free = shutil.disk_usage(root).free
        say(free >= 5 * 1024 ** 3, f"Espaço livre: {readable(free)}.",
            f"Pouco espaço livre: {readable(free)}. Deixe pelo menos 5 GB.")
    except OSError:
        say(False, "", "Não consegui ver o espaço livre.")
    blocked = []
    for name in ("Brutos", "Prontos", "Projetos", "Processados", "Temp", "Cortados", "Fotos"):
        folder = root / name
        try:
            folder.mkdir(exist_ok=True)
            with tempfile.TemporaryFile(dir=folder):
                pass
        except OSError:
            blocked.append(name)
    say(not blocked, "Pastas do app: dá para gravar.", f"Não consigo gravar em: {', '.join(blocked)}.")
    for name, title in (("pasta_videos", "vídeos"), ("pasta_fotos", "fotos")):
        chosen = get(root, name)
        if chosen:
            say(Path(chosen).is_dir(), f"Pasta dos {title}: encontrada." if title == "vídeos" else "Pasta das fotos: encontrada.",
                f"A pasta escolhida para {title} não foi encontrada: estou salvando na pasta do app.")
    copies = get(root, "copia_pasta")
    if copies:
        say(Path(copies).is_dir(), "Pasta da cópia: encontrada.", "A pasta da cópia não foi encontrada.")
    return found
