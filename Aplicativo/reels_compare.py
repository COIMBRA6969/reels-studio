"""Compara um Reel pronto com a referência e corrige cor e volume numa cópia.

Tudo é medido no próprio computador. O vídeo pronto nunca é alterado: a versão
corrigida ganha outro nome. Ritmo, duração e formato dependem da montagem, por
isso viram orientação em vez de correção automática.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
import json
import math
import os
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import tempfile

GOOD, NEAR, FAR = "parecido", "quase", "diferente"
SAMPLE = (72, 128)
MAX_SECONDS = 120
HDR = {"smpte2084", "arib-std-b67"}
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class CompareError(RuntimeError):
    pass


@dataclass
class Item:
    key: str
    title: str
    level: str
    reference: str
    mine: str
    advice: str
    fixable: bool = False


def _tools(root: Path) -> Path:
    return Path(root) / "Ferramentas" / "ffmpeg"


def _run(command, *, timeout=300) -> subprocess.CompletedProcess:
    try:
        done = subprocess.run([str(part) for part in command], capture_output=True, stdin=subprocess.DEVNULL,
                              timeout=timeout, creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        raise CompareError("A comparação demorou demais. Feche outros programas e tente de novo.") from None
    if done.returncode:
        detail = done.stderr.decode("utf-8", "replace")[-600:]
        message = ("Não consegui salvar o arquivo. Confira o espaço no disco."
                   if re.search("No space left|Permission denied|Error opening output", detail)
                   else "Não consegui ler um dos vídeos. Ele pode estar incompleto ou danificado.")
        raise CompareError(message) from RuntimeError(detail)
    return done


def _probe(root: Path, path: Path) -> dict:
    data = json.loads(_run([_tools(root) / "ffprobe.exe", "-v", "error", "-show_streams", "-show_format",
                            "-of", "json", path], timeout=30).stdout)
    video = next((s for s in data["streams"] if s["codec_type"] == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
    if video is None:
        raise CompareError(f"{path.name} não tem imagem de vídeo.")
    return {"seconds": float(data["format"].get("duration") or 0),
            "audio": any(s["codec_type"] == "audio" for s in data["streams"]),
            "hdr": video.get("color_transfer") in HDR}


def _colour(root: Path, path: Path):
    """Small RGB samples along the video, values from 0 to 1."""
    import numpy as np

    width, height = SAMPLE
    raw = _run([_tools(root) / "ffmpeg.exe", "-v", "error", "-nostdin", "-t", MAX_SECONDS, "-i", path, "-map", "0:V:0",
                "-vf", f"fps=2,scale={width}:{height}:flags=area:in_color_matrix=bt709,format=rgb24",
                "-f", "rawvideo", "pipe:1"], timeout=180).stdout
    size = width * height * 3
    if len(raw) < size:
        raise CompareError(f"Não consegui ler a imagem de {path.name}.")
    return np.frombuffer(raw[:len(raw) // size * size], np.uint8).reshape(-1, 3).astype("float32") / 255


def _look(pixels) -> dict:
    luma = pixels @ (0.2126, 0.7152, 0.0722)
    return {"light": float(luma.mean()), "contrast": float(luma.std()),
            "colour": float((pixels.max(1) - pixels.min(1)).mean()),
            "warmth": float((pixels[:, 0] - pixels[:, 2]).mean())}


def _loudness(root: Path, path: Path) -> float | None:
    text = _run([_tools(root) / "ffmpeg.exe", "-hide_banner", "-nostdin", "-t", MAX_SECONDS, "-i", path, "-map", "0:a:0",
                 "-af", "ebur128", "-f", "null", "-"], timeout=180).stderr.decode("utf-8", "replace")
    found = re.findall(r"I:\s+(-?[\d.]+) LUFS", text)
    value = float(found[-1]) if found else -70.0
    return value if value > -60 else None


def measure(root: Path, path: Path) -> dict:
    from reels_reference import reference_timeline

    root, path = Path(root), Path(path).resolve(strict=True)
    facts = _probe(root, path)
    with ThreadPoolExecutor(3) as pool:
        colour = pool.submit(_colour, root, path)
        sound = pool.submit(_loudness, root, path) if facts["audio"] else None
        scenes = pool.submit(reference_timeline, path, _tools(root))
        timeline, seconds, width, height = scenes.result()
        facts.update(pixels=colour.result(), loudness=sound.result() if sound else None)
    lengths = [scene["end"] - scene["start"] for scene in timeline["scenes"]]
    facts.update(look=_look(facts["pixels"]), scenes=len(lengths), first=lengths[0], shot=statistics.median(lengths),
                 seconds=seconds, shape=height / width)
    return facts


def _level(value: float, good: float, near: float) -> str:
    return GOOD if value <= good else NEAR if value <= near else FAR


def _number(value: float) -> str:
    return f"{value:.1f}".replace(".", ",")


def _items(ref: dict, mine: dict) -> list[Item]:
    items = []
    gap = abs(mine["seconds"] - ref["seconds"]) / max(ref["seconds"], 0.1)
    longer = mine["seconds"] > ref["seconds"]
    level = _level(gap, 0.12, 0.35)
    items.append(Item("duration", "Duração", level, _number(ref["seconds"]) + " s", _number(mine["seconds"]) + " s",
                      "Duração parecida." if level == GOOD else
                      f"O seu está {_number(abs(mine['seconds'] - ref['seconds']))} s mais {'longo' if longer else 'curto'}. "
                      + ("Corte partes em Ver e cortar." if longer else "Adicione mais cenas, se quiser igualar.")))

    ratio = mine["shot"] / max(ref["shot"], 0.05)
    level = _level(abs(math.log2(max(ratio, 0.01))), 0.4, 1.0)
    items.append(Item("rhythm", "Ritmo dos cortes", level,
                      f"{ref['scenes']} cena(s), cerca de {_number(ref['shot'])} s cada",
                      f"{mine['scenes']} cena(s), cerca de {_number(mine['shot'])} s cada",
                      "Ritmo parecido." if level == GOOD else
                      "O seu troca de cena mais devagar. Use mais partes ou trechos mais curtos." if ratio > 1 else
                      "O seu troca de cena mais rápido. Use trechos mais longos ou menos partes."))

    level = _level(abs(mine["shape"] - ref["shape"]), 0.06, 0.4)
    items.append(Item("shape", "Formato da tela", level, "em pé" if ref["shape"] > 1.1 else "deitado ou quadrado",
                      "em pé" if mine["shape"] > 1.1 else "deitado ou quadrado",
                      "Mesmo formato." if level == GOOD else "O formato é diferente da referência."))

    if ref["hdr"] or mine["hdr"]:
        items.append(Item("colour", "Luz e cores", NEAR, "—", "—",
                          "Um dos vídeos usa HDR, então a cor não pode ser comparada com segurança."))
    else:
        a, b = ref["look"], mine["look"]
        parts = [(abs(b["light"] - a["light"]) / 0.10, "claro" if b["light"] > a["light"] else "escuro"),
                 (abs(b["contrast"] - a["contrast"]) / 0.07, "contrastado" if b["contrast"] > a["contrast"] else "sem contraste"),
                 (abs(b["colour"] - a["colour"]) / 0.09, "colorido" if b["colour"] > a["colour"] else "apagado"),
                 (abs(b["warmth"] - a["warmth"]) / 0.09, "amarelado" if b["warmth"] > a["warmth"] else "azulado")]
        level = _level(max(value for value, _ in parts), 0.6, 1.3)
        words = [name for value, name in sorted(parts, reverse=True) if value > 0.6][:2]
        text = " e ".join("mais " + name if name != "sem contraste" else "com menos contraste" for name in words)
        items.append(Item("colour", "Luz e cores", level, f"luz {a['light'] * 100:.0f}, cor {a['colour'] * 100:.0f}",
                          f"luz {b['light'] * 100:.0f}, cor {b['colour'] * 100:.0f}",
                          "Luz e cores parecidas." if level == GOOD else f"O seu está {text}.", level != GOOD))

    a, b = ref["loudness"], mine["loudness"]
    if b is None:
        items.append(Item("sound", "Volume", GOOD if a is None else FAR, "sem som" if a is None else f"{a:.0f} LUFS",
                          "sem som", "Os dois estão sem som." if a is None else "O seu está sem som. Adicione uma música ou fala."))
    elif a is None:
        items.append(Item("sound", "Volume", GOOD, "sem som", f"{b:.0f} LUFS", "A referência não tem som para comparar."))
    else:
        # A quiet reference is fine to match, and so is the usual loudness for Reels.
        level = _level(min(abs(a - b), abs(_sound_target(a) - b)), 1.5, 4)
        items.append(Item("sound", "Volume", level, f"{a:.0f} LUFS", f"{b:.0f} LUFS",
                          "Volume adequado." if level == GOOD else
                          f"O seu está mais {'alto' if b > _sound_target(a) else 'baixo'}.", level != GOOD))
    return items


def _sound_target(reference: float) -> float:
    return min(-11.0, max(-18.0, reference))


def _caption_item(root: Path, ref: dict, mine: dict, reference: Path, result: Path) -> Item | None:
    from reels_caption_check import RIGHT, WRONG, both, judge

    try:
        wanted, made = both(root, reference, result, (ref["first"], mine["first"]))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return None
    verdict = judge(made, wanted)
    if verdict is None or not wanted and verdict[0] == RIGHT:
        return None
    line = lambda text: " ".join(text.split()) or "sem texto"
    return Item("caption", "Legenda", GOOD if verdict[0] == RIGHT else FAR if verdict[0] == WRONG else NEAR,
                line(wanted), line(made), verdict[1])


def compare(root: Path, reference: Path, result: Path, report=lambda text: None, *, captions: bool = True) -> dict:
    root = Path(root)
    try:
        reference, result = (Path(path).resolve(strict=True) for path in (reference, result))
    except OSError:
        raise CompareError("Um dos vídeos não está mais no lugar. Escolha o arquivo de novo.") from None
    if reference == result:
        raise CompareError("Escolha dois vídeos diferentes para comparar.")
    report("Medindo a referência…")
    ref = measure(root, reference)
    report("Medindo o seu Reel…")
    mine = measure(root, result)
    items = _items(ref, mine)
    if captions:
        report("Conferindo a legenda…")
        caption = _caption_item(root, ref, mine, reference, result)
        if caption is not None:
            items.insert(0, caption)
    points = {GOOD: 2, NEAR: 1, FAR: 0}
    total = sum(points[item.level] for item in items) / (2 * len(items))
    worst = [item for item in items if item.level == FAR]
    summary = ("Ficou bem parecido com a referência." if total >= 0.8 and not worst else
               "Ficou no caminho, com alguns pontos para ajustar." if total >= 0.5 else
               "Ainda está bem diferente da referência.")
    return {"summary": summary, "items": items, "fixable": any(item.fixable for item in items),
            "reference": reference, "result": result, "_ref": ref, "_mine": mine}


def _curve(values, shift, contrast):
    """Black and white stay put, so white captions remain white."""
    middle = 4 * values * (1 - values)
    return values + middle * (shift + contrast * (values - 0.5))


def _correction(ref: dict, mine: dict, strength: float = 0.7) -> dict:
    """Move part of the way to the reference: a different subject needs its own colours."""
    import numpy as np

    a, b, pixels = ref["look"], mine["look"], mine["pixels"]
    goal = {key: b[key] + strength * (a[key] - b[key]) for key in a}
    luma = pixels @ (0.2126, 0.7152, 0.0722)
    room = max(0.25, float((4 * luma * (1 - luma)).mean()))
    contrast = min(np.linspace(-0.3, 0.3, 25), key=lambda k: abs(float(_curve(luma, 0, k).std()) - goal["contrast"]))
    moved = float(_curve(luma, 0, contrast).mean())
    light = max(-0.14, min(0.14, (goal["light"] - moved) / room))
    saturation = max(0.75, min(1.5, goal["colour"] / max(b["colour"], 0.02)))
    warm = max(-0.05, min(0.05, (goal["warmth"] - b["warmth"] * saturation) / 2))
    return {"light": light, "contrast": float(contrast), "saturation": saturation, "warm": warm}


def _colour_filter(values: dict) -> str:
    """Change brightness and colour strength separately, so hues stay as filmed."""
    t = "((val-16)/219)"
    luma = f"clip(16+219*({t}+4*{t}*(1-{t})*({values['light']:.5f}+{values['contrast']:.5f}*({t}-0.5))),16,235)"
    chroma = f"clip(128+(val-128)*{values['saturation']:.5f},16,240)"
    chain = f"scale=in_color_matrix=bt709:out_color_matrix=bt709:out_range=tv,format=yuv420p,lutyuv=y='{luma}':u='{chroma}':v='{chroma}'"
    if abs(values["warm"]) >= 0.01:  # midtones only: white captions remain white
        chain += (f",scale=in_color_matrix=bt709:in_range=tv,format=gbrp,colorbalance=rm={values['warm']:.4f}:bm={-values['warm']:.4f},"
                  "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p")
    return chain


def _free_name(result: Path) -> Path:
    stem = re.sub(r"_AJUSTADO(?: \d+)?$", "", result.stem)
    for number in range(1, 1000):
        path = result.with_name(f"{stem}_AJUSTADO{'' if number == 1 else f' {number}'}.mp4")
        if not path.exists():
            return path
    raise CompareError("Já existem muitas versões ajustadas deste vídeo.")


def _adjust(root: Path, comparison: dict, made: Path) -> None:
    source = comparison["result"]
    ref, mine = comparison["_ref"], comparison["_mine"]
    wanted = {item.key for item in comparison["items"] if item.fixable}
    if not wanted:
        raise CompareError("Não há cor ou volume para ajustar.")
    video = (["-vf", _colour_filter(_correction(ref, mine)), "-c:v", "libx264", "-preset", "veryfast", "-crf", "16",
              "-pix_fmt", "yuv420p", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
              "-color_range", "tv"] if "colour" in wanted else ["-c:v", "copy"])
    audio = ["-c:a", "copy"]
    if "sound" in wanted:
        gain = max(-12.0, min(12.0, _sound_target(ref["loudness"]) - mine["loudness"]))
        audio = ["-af", f"volume={gain:.2f}dB,alimiter=limit=0.89:level=disabled,aresample=48000",
                 "-c:a", "aac", "-b:a", "256k"]
    _run([_tools(root) / "ffmpeg.exe", "-v", "error", "-nostdin", "-i", source, "-map", "0:V:0", "-map", "0:a:0?",
          *video, *audio, "-movflags", "+faststart", made], timeout=1800)
    if abs(_probe(root, made)["seconds"] - mine["seconds"]) > 0.25:
        raise CompareError("A versão ajustada saiu com a duração errada e foi descartada. O original está intacto.")


def match_in_place(root: Path, reference: Path, video: Path, report=lambda text: None) -> list[str]:
    """Bring a just-exported file closer to its reference; return what changed.

    Only for a file the app has just created. It is replaced in one step after
    the adjusted version is complete, so a failure leaves the first export.
    """
    comparison = compare(root, reference, video, report, captions=False)
    changed = [item.key for item in comparison["items"] if item.fixable]
    if changed:
        report("Aproximando cor e volume da referência…")
        made = comparison["result"].with_name(f".ajuste_{os.getpid()}_{video.stem}.mp4")
        try:
            _adjust(Path(root), comparison, made)
            os.replace(made, video)
        except OSError:
            raise CompareError("Não consegui aplicar a cor e o volume da referência. O vídeo ficou como estava.") from None
        finally:
            made.unlink(missing_ok=True)
    return changed


def correct(root: Path, comparison: dict, report=lambda text: None) -> Path:
    """Export an adjusted copy beside the finished Reel and return its path."""
    root, source = Path(root), comparison["result"]
    report("Ajustando uma cópia do seu Reel…")
    scratch = root / "Temp"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ajuste_", dir=scratch) as folder:
        made = Path(folder) / "ajustado.mp4"
        _adjust(root, comparison, made)
        while True:
            target = _free_name(source)
            try:
                # A copy, not a hard link: it takes the permissions of Prontos.
                with made.open("rb") as origin, target.open("xb") as copy:  # never overwrites
                    shutil.copyfileobj(origin, copy, 1 << 20)
            except FileExistsError:
                continue
            except OSError:
                target.unlink(missing_ok=True)
                raise CompareError("Não consegui salvar a versão ajustada. Confira o espaço no disco.") from None
            return target


def side_by_side(root: Path, reference: Path, result: Path, output: Path) -> Path:
    """Reference on the left, finished Reel on the right, with the Reel's sound."""
    fit = "scale=540:960:force_original_aspect_ratio=decrease,pad=540:960:-1:-1,setsar=1,fps=30"
    longest = max(_probe(root, reference)["seconds"], _probe(root, result)["seconds"])
    chain = (f"[0:V:0]{fit},tpad=stop_mode=clone:stop_duration={longest:.3f}[a];"
             f"[1:V:0]{fit},tpad=stop_mode=clone:stop_duration={longest:.3f}[b];[a][b]hstack,format=yuv420p[v]")
    _run([_tools(root) / "ffmpeg.exe", "-v", "error", "-nostdin", "-y", "-i", reference, "-i", result,
          "-filter_complex", chain, "-map", "[v]", "-map", "1:a:0?", "-t", f"{longest:.3f}",
          "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-c:a", "aac", "-movflags", "+faststart", output],
         timeout=600)
    return output


def as_text(comparison: dict) -> str:
    marks = {GOOD: "✓", NEAR: "~", FAR: "✗"}
    lines = [comparison["summary"], ""]
    for item in comparison["items"]:
        lines.append(f"{marks[item.level]} {item.title}: {item.advice}  (referência: {item.reference} | seu: {item.mine})")
    return "\n".join(lines)


def public(comparison: dict) -> dict:
    return {"summary": comparison["summary"], "items": [asdict(item) for item in comparison["items"]]}
