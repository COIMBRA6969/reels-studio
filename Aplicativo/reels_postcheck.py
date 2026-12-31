"""Confere um Reel pronto antes da publicação. Só lê; nunca altera arquivos.

Marcas de IA também são procuradas nos originais usados na edição, porque uma
foto perde a marca quando vira vídeo e a pessoa ainda precisa saber para
decidir sobre o aviso de IA ao postar.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
import subprocess

from reels_names import project_of
from reels_compare import CompareError, _loudness, _run, _tools

OK, WARN = "certo", "atenção"
AI_MARKS = re.compile(rb"trainedalgorithmicmedia|compositewithtrained|algorithmicmedia|c2pa\.ai_|"
                      rb"stable diffusion|midjourney|dall(?:-|\xc2\xb7)e\b|dall[ -]?e[ -]?[23]\b|made with google ai|sd-metadata", re.I)
CREDENTIALS = re.compile(rb"jumbf?c2pa|c2pa\.(?:claim|assertions|signature)|contentcredentials", re.I)
MEDIA = {".mp4", ".mov", ".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".avif", ".bmp", ".tif", ".tiff"}


@dataclass
class Check:
    title: str
    level: str
    text: str


def ai_marks(path: Path) -> str | None:
    """Return "ia", "credencial" or None from marks left by the creating program."""
    credential, tail = False, b""
    with Path(path).open("rb") as file:
        while chunk := file.read(4 << 20):
            block = tail + chunk
            if AI_MARKS.search(block):
                return "ia"
            credential = credential or bool(CREDENTIALS.search(block))
            tail = block[-64:]
    return "credencial" if credential else None


def photo_alert(paths) -> tuple[bool, str]:
    """(precisa de atenção?, frase) sobre a marca de IA dos arquivos (fotos e vídeos) usados numa edição."""
    marked, credentials, unread = [], [], 0
    for path in dict.fromkeys(Path(path) for path in paths):
        try:
            mark = ai_marks(path)
        except OSError:
            unread += 1
            continue
        if mark:
            (marked if mark == "ia" else credentials).append(path.name if len(path.name) < 40 else path.name[:36] + "…")
    if marked:
        return True, (f"Aviso de IA: encontrei marca de IA em {', '.join(marked[:3])}. A rede pode mostrar como feita com IA. "
                      "Se a cena parece real, marque o aviso de IA ao postar.")
    if credentials:
        return True, (f"Aviso de IA: {', '.join(credentials[:3])} tem um selo de origem, e a rede pode mostrar isso. "
                      "Se foi criada com IA, marque o aviso ao postar.")
    if unread or not paths:
        return True, "Aviso de IA: não consegui conferir o arquivo original. Se foi criado com IA, marque o aviso ao postar."
    return False, ("Aviso de IA: nenhuma marca de IA nos arquivos usados. Se algum foi criado com IA e parece real, "
                   "marque o aviso ao postar.")


def find_sources(root: Path, video: Path) -> list[Path]:
    """Originals archived under the same project name, when they can be found."""
    name = project_of(video).casefold()
    archive = Path(root) / "Processados"
    found = []
    if archive.is_dir():
        # Redoing a name archives it as name_date_time_code: use the newest one.
        stamp = re.compile(r"_(\d{8}_\d{6})_[0-9a-f]{8}$")
        label = lambda item: item.name if item.is_dir() else item.stem
        same = [item for item in archive.iterdir() if stamp.sub("", label(item)).casefold() == name]
        if same:
            item = max(same, key=lambda i: match[1] if (match := stamp.search(label(i))) else "")
            found.extend(item.rglob("*") if item.is_dir() else [item])
    return [path for path in found if path.is_file() and path.suffix.casefold() in MEDIA][:200]


def check(root: Path, video: Path, sources=None, report=lambda text: None, *, reference: Path | None = None) -> dict:
    root, video = Path(root), Path(video)
    if not video.is_file():
        raise CompareError("O vídeo não está mais no lugar. Escolha o arquivo de novo.")
    sources = find_sources(root, video) if sources is None else [Path(path) for path in sources]
    report("Conferindo o vídeo…")
    data = json.loads(_run([_tools(root) / "ffprobe.exe", "-v", "error", "-show_streams", "-show_format", "-of", "json",
                            video], timeout=30).stdout)
    picture = next((s for s in data["streams"] if s["codec_type"] == "video"), None)
    if picture is None:
        raise CompareError("Esse arquivo não tem imagem de vídeo.")
    checks = []

    marked, credentials, unread = [], [], 0
    for path in [video, *sources]:
        try:
            mark = ai_marks(path)
        except OSError:
            unread += 1
            continue
        if mark:
            (marked if mark == "ia" else credentials).append(path.name)
    if marked:
        checks.append(Check("Aviso de IA", WARN, f"Encontrei marca de IA em: {', '.join(marked[:3])}. "
                            "Se a cena parece real, marque o aviso de IA ao postar."))
    elif credentials:
        checks.append(Check("Aviso de IA", WARN, f"{', '.join(credentials[:3])} tem um selo de origem. "
                            "Se você criou essa parte com IA, marque o aviso ao postar."))
    else:
        where = "no vídeo nem nos originais" if sources else "no vídeo. Não achei os originais para conferir"
        checks.append(Check("Aviso de IA", OK, f"Nenhuma marca de IA {where}. "
                            "Se você usou alguma imagem realista criada por IA, marque o aviso ao postar."))
    if unread:
        checks.append(Check("Arquivos", WARN, f"Não consegui ler {unread} arquivo(s) original(is)."))

    tags = {key.casefold(): str(value) for part in (data["format"], *data["streams"])
            for key, value in part.get("tags", {}).items()}
    private = [label for label, words in (("localização", ("location", "gps")), ("modelo do aparelho", ("make", "model")))
               if any(re.search(rf"(?:^|[._-]){word}", key) for key in tags for word in words)]
    checks.append(Check("Dados pessoais", WARN if private else OK,
                        f"O arquivo guarda: {' e '.join(private)}." if private else
                        "Sem localização nem modelo do celular no arquivo."))

    width, height = int(picture["width"]), int(picture["height"])
    turned = any(abs(int(float(item.get("rotation", 0)))) % 180 == 90 for item in picture.get("side_data_list", []))
    width, height = (height, width) if turned else (width, height)
    vertical, large = abs(height / width - 16 / 9) < 0.02, min(width, height) >= 1080
    checks.append(Check("Tela", OK if vertical and large else WARN, f"{width}x{height}. " + (
        "Formato certo para Reels." if vertical and large else
        "O formato não é em pé (9:16); o Instagram pode cortar." if not vertical else
        "A resolução está abaixo de 1080p.")))

    from reels_caption_check import RIGHT, both, judge, opening_text

    try:
        wanted, made = (both(root, reference, video) if reference is not None and Path(reference).is_file()
                        else (None, opening_text(root, video)))
        verdict = judge(made, wanted)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        verdict = None
    if verdict is not None:
        checks.append(Check("Legenda", OK if verdict[0] == RIGHT else WARN, verdict[1]))

    seconds = float(data["format"].get("duration") or 0)
    limit = 180
    checks.append(Check("Duração", OK if 3 <= seconds <= limit else WARN, f"{seconds:.0f} segundos. " + (
        "Tamanho bom para Reels." if 3 <= seconds <= limit else
        "Passa de 3 minutos; o alcance no Reels pode ser menor." if seconds > limit else "Curto demais para um Reel.")))

    loud = _loudness(root, video) if any(s["codec_type"] == "audio" for s in data["streams"]) else None
    checks.append(Check("Som", OK if loud is not None and -20 <= loud <= -9 else WARN,
                        "O vídeo está sem som." if loud is None else
                        "O som está baixo." if loud < -20 else "O som está muito alto." if loud > -9 else "Volume bom."))
    pending = [item.title for item in checks if item.level == WARN]
    return {"summary": "Tudo certo para postar." if not pending else f"Veja antes de postar: {', '.join(pending)}.",
            "checks": checks, "sources": len(sources)}
