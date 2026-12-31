"""Offline estimate of a burned caption's nearest installed font/style.

Matches the supplied words to white glyph pixels; it does not run OCR, identify
people, upload frames, or claim to recover a font's original name. Sizes and
centers use a 1080x1920 canvas. Low-confidence results are explicitly marked.
"""
from __future__ import annotations

from collections import defaultdict
from functools import lru_cache
import math
import os
from pathlib import Path
import re
import statistics
import subprocess
import tempfile
import time
import unicodedata


TIME_BUDGET = 85.0
ANALYSIS_WIDTH = 540
FACES = (
    ("times.ttf", "Times New Roman", "serif", False, False),
    ("timesbd.ttf", "Times New Roman", "serif", True, False),
    ("georgia.ttf", "Georgia", "serif", False, False),
    ("georgiab.ttf", "Georgia", "serif", True, False),
    ("cambria.ttc", "Cambria", "serif", False, False),
    ("constan.ttf", "Constantia", "serif", False, False),
    ("arial.ttf", "Arial", "sans", False, False),
    ("arialbd.ttf", "Arial", "sans", True, False),
    ("ariblk.ttf", "Arial Black", "sans", False, False),
    ("calibri.ttf", "Calibri", "sans", False, False),
    ("calibrib.ttf", "Calibri", "sans", True, False),
    ("segoeui.ttf", "Segoe UI", "sans", False, False),
    ("segoeuib.ttf", "Segoe UI", "sans", True, False),
    ("tahoma.ttf", "Tahoma", "sans", False, False),
    ("tahomabd.ttf", "Tahoma", "sans", True, False),
    ("verdana.ttf", "Verdana", "sans", False, False),
    ("verdanab.ttf", "Verdana", "sans", True, False),
    ("trebuc.ttf", "Trebuchet MS", "sans", False, False),
    ("trebucbd.ttf", "Trebuchet MS", "sans", True, False),
    ("impact.ttf", "Impact", "sans", False, False),
    ("bahnschrift.ttf#700,100", "Bahnschrift", "sans", True, False),
    ("bahnschrift.ttf#700,75", "Bahnschrift Condensed", "sans", True, False),
)


# O FFmpeg não encontra esta largura da fonte: a legenda de abertura é desenhada pelo próprio app.
DRAWN_FONTS = {"Bahnschrift Condensed"}
WORD_SPACE = .55  # as letras estreitas dos aplicativos de Reels têm as palavras mais juntas


def draw_words(draw, position, text: str, font, *, space: float = 1.0, **options) -> float:
    """Draw one line on its baseline with adjustable gaps; return its width. draw=None only measures."""
    x, y = position
    start, gap = x, font.getlength(" ") * space
    for index, word in enumerate(text.split(" ")):
        x += gap if index else 0
        if word:
            if draw is not None:
                draw.text((x, y), word, anchor="ls", font=font, **options)
            x += font.getlength(word)
    return x - start


def subtitle_style(style: dict | None) -> dict | None:
    """The nearest equivalent the FFmpeg subtitle renderer can draw."""
    if style is None or style["font"] not in DRAWN_FONTS:
        return style
    return dict(style, font="Bahnschrift", scale_x=max(60, round(style.get("scale_x", 100) * .78)))


def load_face(path: str, size: int):
    """Open an installed font; "file.ttf#weight,width" selects one shape of a variable font."""
    from PIL import ImageFont
    name, _, axes = str(path).partition("#")
    font = ImageFont.truetype(name, size)
    if axes:
        font.set_variation_by_axes([int(value) for value in axes.split(",")])
    return font


def _fallback(reason: str) -> dict:
    return {"font": "Arial", "size1080": 75, "bold": True, "italic": False,
            "primary_rgb": (255, 255, 255), "outline_rgb": (0, 0, 0),
            "outline1080": 3.0, "shadow1080": 1.0, "scale_x": 100,
            "center1080": None, "position_confident": False, "confidence": 0.0,
            "family": "unknown", "method": "fallback", "approximate": True,
            "reason": reason}


def _count(mask) -> int:
    return mask.histogram()[255]


def _white_edges(frame, *, minimum: int = 180, edge_window: int = 7):
    from PIL import ImageChops, ImageFilter
    red, green, blue = frame.split()
    low = ImageChops.darker(ImageChops.darker(red, green), blue)
    high = ImageChops.lighter(ImageChops.lighter(red, green), blue)
    bright = low.point(lambda value: 255 if value >= minimum else 0)
    neutral = ImageChops.subtract(high, low).point(lambda value: 255 if value <= 65 else 0)
    dark = frame.convert("L").point(lambda value: 255 if value < 90 else 0)
    near_dark = dark.filter(ImageFilter.MaxFilter(edge_window))
    return ImageChops.multiply(ImageChops.multiply(bright, neutral), near_dark)


def _components(mask) -> list[tuple[int, int, int, int, int]]:
    """Small connected components; all coordinates stay in the analysis frame."""
    from PIL import ImageFilter
    width, height = mask.size
    pixels = bytearray(mask.filter(ImageFilter.MaxFilter(3)).tobytes())
    components = []
    for origin, value in enumerate(pixels):
        if not value:
            continue
        pixels[origin] = 0
        queue, count = [origin], 0
        x0 = x1 = origin % width
        y0 = y1 = origin // width
        while queue:
            at = queue.pop()
            x, y = at % width, at // width
            count += 1
            x0, x1, y0, y1 = min(x0, x), max(x1, x), min(y0, y), max(y1, y)
            for dy in (-1, 0, 1):
                if not 0 <= y + dy < height:
                    continue
                for dx in (-1, 0, 1):
                    if not (dx or dy) or not 0 <= x + dx < width:
                        continue
                    neighbour = at + dy * width + dx
                    if pixels[neighbour]:
                        pixels[neighbour] = 0
                        queue.append(neighbour)
        w, h = x1 - x0 + 1, y1 - y0 + 1
        if 4 <= h <= height * .14 and 2 <= w <= max(55, h * 4) and count >= 7:
            components.append((x0, y0, x1 + 1, y1 + 1, count))
    return components[:2000]


def _line_boxes(mask, characters: int) -> list[tuple[int, int, int, int]]:
    components = _components(mask)
    found = set()
    for anchor in components:
        left, top, right, bottom, _ = anchor
        height = bottom - top
        if height < 9:
            continue
        row = []
        for box in components:
            h = box[3] - box[1]
            overlap = min(bottom, box[3]) - max(top, box[1])
            if (.2 * height <= h <= 1.9 * height and overlap >= .48 * min(height, h)
                    and (h < .5 * height or abs((top + bottom) - (box[1] + box[3])) <= height)):
                row.append(box)
        row.sort()
        groups = []
        for box in row:
            if not groups or box[0] - max(item[2] for item in groups[-1]) > max(6, .75 * height):
                groups.append([])
            groups[-1].append(box)
        for group in groups:
            if len(group) < 2:
                continue
            bbox = (min(box[0] for box in group), min(box[1] for box in group),
                    max(box[2] for box in group), max(box[3] for box in group))
            ink = mask.crop(bbox)
            tight = ink.getbbox()
            if tight is None:
                continue
            bbox = (bbox[0] + tight[0], bbox[1] + tight[1], bbox[0] + tight[2], bbox[1] + tight[3])
            w, h = bbox[2] - bbox[0], bbox[3] - bbox[1]
            if h >= 8 and w >= max(30, 1.2 * h) and w <= mask.width * .95:
                found.add(bbox)
                large = [item for item in group if item[3] - item[1] >= .5 * height]
                baseline = round(statistics.median(item[3] for item in large)) if large else bbox[3]
                if bbox[3] - baseline > .22 * height and baseline > bbox[1] + 8:
                    found.add((bbox[0], bbox[1], bbox[2], baseline))

    def rank(box):
        w, h = box[2] - box[0], box[3] - box[1]
        density = _count(mask.crop(box)) / (w * h)
        return abs(math.log(max(.1, w / h) / max(1.8, characters * .53))) + abs(density - .35)

    ordered = sorted(found, key=rank)
    unique = []
    for box in ordered:
        if not any(max(abs(a - b) for a, b in zip(box, old)) <= 4 for old in unique):
            unique.append(box)
    return unique[:12]


@lru_cache(maxsize=256)
def _font(path: str, size: int):
    return load_face(path, size)


def _render_text(path: str, size: int, text: str):
    from PIL import Image, ImageDraw
    font = _font(path, size)
    if path.endswith("#700,75"):
        mask = Image.new("L", (round(font.getlength(text)) + 8, size * 2))
        draw_words(ImageDraw.Draw(mask), (4, round(size * 1.4)), text, font, space=WORD_SPACE, fill=255)
        mask = mask.point(lambda value: 255 if value >= 150 else 0)
        tight = mask.getbbox()
        return mask.crop(tight) if tight else None
    box = font.getbbox(text)
    mask = Image.new("L", (max(1, box[2] - box[0] + 4), max(1, box[3] - box[1] + 4)))
    ImageDraw.Draw(mask).text((2 - box[0], 2 - box[1]), text, font=font, fill=255)
    mask = mask.point(lambda value: 255 if value >= 150 else 0)
    tight = mask.getbbox()
    return mask.crop(tight) if tight else None


def _score(observed, template, observed_count: int, observed_dilated) -> float:
    from PIL import ImageChops, ImageFilter
    expected = _count(template)
    if not expected or not observed_count:
        return 0.0
    exact = 2 * _count(ImageChops.multiply(observed, template)) / (observed_count + expected)
    tolerant = (_count(ImageChops.multiply(observed, template.filter(ImageFilter.MaxFilter(3))))
                + _count(ImageChops.multiply(observed_dilated, template))) / (observed_count + expected)
    return .77 * exact + .23 * tolerant


def _match(frame, lines: list[str], faces: list[tuple], deadline: float, *, bright: bool = False) -> dict | None:
    from PIL import Image, ImageFilter
    line_index = max(range(len(lines)), key=lambda index: len(lines[index]))
    line = lines[line_index].strip('"“”')
    variants = list(dict.fromkeys((line, '"' + line + '"', '“' + line + '”')))
    # Extra-bright glyphs against a light background need a tighter threshold
    # and a larger search radius to retain the inside of their thick outline.
    mask = _white_edges(frame, minimum=220, edge_window=13) if bright else _white_edges(frame)
    minimum_ratio = .47 if bright else .64
    boxes = _line_boxes(mask, len(line))
    best, family_scores, face_matches = None, defaultdict(float), {}
    for box in boxes[:8]:
        observed = mask.crop(box)
        w, h = observed.size
        count = _count(observed)
        dilated = observed.filter(ImageFilter.MaxFilter(3))
        for face in faces:
            if time.monotonic() >= deadline:
                break
            path, name, family, bold, italic = face
            for text in variants:
                sample = _render_text(path, 100, text)
                if sample is None:
                    continue
                estimated = max(10, min(160, round(100 * h / sample.height)))
                for size in {estimated, max(10, estimated - 2), min(160, estimated + 2)}:
                    rendered = _render_text(path, size, text)
                    if rendered is None or not minimum_ratio <= w / rendered.width <= 1.42:
                        continue
                    ratio = w / rendered.width
                    template = rendered.resize((w, h), Image.Resampling.LANCZOS).point(lambda value: 255 if value >= 128 else 0)
                    score = _score(observed, template, count, dilated) - .075 * abs(math.log(ratio))
                    family_scores[family] = max(family_scores[family], score)
                    if path not in face_matches or score > face_matches[path]["score"]:
                        face_matches[path] = dict(score=score, face=face, size=size, text=text, scale_x=round(ratio * 100),
                                    box=box, template=template, boxes=boxes, line_index=line_index,
                                    line_count=len(lines))
        if time.monotonic() >= deadline:
            break
    # A second known line is independent shape evidence. This is especially
    # useful for condensed serif captions: the E's serifs must not be ignored
    # just because a sans font happened to fit the long line's word spacing.
    family_scores.clear()
    for path, candidate in face_matches.items():
        box = candidate["box"]
        line_height = box[3] - box[1]
        evidence = []
        for other_index, other_line in enumerate(lines):
            if other_index == line_index or time.monotonic() >= deadline:
                continue
            expected_y = (box[1] + box[3]) / 2 + (other_index - line_index) * line_height * 1.25
            nearby = [other for other in boxes if other != box
                      and abs((other[1] + other[3]) / 2 - expected_y) <= line_height * .65
                      and abs((other[0] + other[2] - box[0] - box[2]) / 2) < .4 * (box[2] - box[0])]
            other_best = 0.0
            for other in nearby:
                observed = mask.crop(other)
                count = _count(observed)
                dilated = observed.filter(ImageFilter.MaxFilter(3))
                for text in {other_line, other_line.rstrip(":")}:
                    sample = _render_text(path, 100, text)
                    if sample is None:
                        continue
                    size = max(10, min(160, round(100 * observed.height / sample.height)))
                    rendered = _render_text(path, size, text)
                    ratio = observed.width / rendered.width
                    if not .5 <= ratio <= 1.5:
                        continue
                    template = rendered.resize(observed.size, Image.Resampling.LANCZOS).point(lambda value: 255 if value >= 128 else 0)
                    other_best = max(other_best, _score(observed, template, count, dilated)
                                     - .05 * abs(math.log(ratio)))
            if other_best >= .40:
                evidence.append(other_best)
        if evidence:
            candidate["score"] = .60 * candidate["score"] + .40 * statistics.mean(evidence)
        family_scores[candidate["face"][2]] = max(family_scores[candidate["face"][2]], candidate["score"])
        if best is None or candidate["score"] > best["score"]:
            best = candidate
    if best is not None:
        best["family_scores"] = dict(family_scores)
    return best


def _caption_center(match: dict, frame_size: tuple[int, int]) -> tuple[float, float] | None:
    box = match["box"]
    width, height = frame_size
    if not 1.5 <= height / width <= 2.0 or match["score"] < .57:
        return None
    selected = [box]
    if match["line_count"] > 1:
        line_height = box[3] - box[1]
        for relative in range(match["line_count"]):
            if relative == match["line_index"]:
                continue
            target_y = (box[1] + box[3]) / 2 + (relative - match["line_index"]) * line_height * 1.25
            candidates = [other for other in match["boxes"] if other != box
                          and abs((other[1] + other[3]) / 2 - target_y) < .55 * line_height
                          and abs((other[0] + other[2] - box[0] - box[2]) / 2) < .35 * (box[2] - box[0])]
            if not candidates:
                return None
            selected.append(min(candidates, key=lambda other: abs((other[1] + other[3]) / 2 - target_y)))
    left, top = min(item[0] for item in selected), min(item[1] for item in selected)
    right, bottom = max(item[2] for item in selected), max(item[3] for item in selected)
    return round((left + right) / 2 / width * 1080, 1), round((top + bottom) / 2 / height * 1920, 1)


def _colors_and_edge(frame, match: dict) -> tuple[tuple, tuple, float]:
    from PIL import Image, ImageChops, ImageFilter
    box = match["box"]
    margin = 6
    context = frame.crop((box[0] - margin, box[1] - margin, box[2] + margin, box[3] + margin))
    template = Image.new("L", context.size)
    template.paste(match["template"], (margin, margin))
    core = template.filter(ImageFilter.MinFilter(3))
    rgb = list(context.getdata())
    body = [pixel for pixel, on in zip(rgb, core.tobytes()) if on and min(pixel) > 170]
    primary = tuple(round(statistics.median(pixel[axis] for pixel in body)) for axis in range(3)) if body else (255, 255, 255)
    if min(primary) >= 220:
        primary = (255, 255, 255)
    dark = context.convert("L").point(lambda value: 255 if value < 80 else 0)
    previous, edge = template, 1.0
    edge_pixels = []
    for radius in range(1, 5):
        expanded = template.filter(ImageFilter.MaxFilter(radius * 2 + 1))
        ring = ImageChops.subtract(expanded, previous)
        total = _count(ring)
        dark_ring = ImageChops.multiply(ring, dark)
        if total and _count(dark_ring) / total >= .46:
            edge = float(radius)
            if radius <= 2:
                edge_pixels.extend(pixel for pixel, on in zip(rgb, dark_ring.tobytes()) if on)
        previous = expanded
    outline = tuple(round(statistics.median(pixel[axis] for pixel in edge_pixels)) for axis in range(3)) if edge_pixels else (0, 0, 0)
    if max(outline) < 45:
        outline = (0, 0, 0)
    return primary, outline, min(6.0, max(1.0, edge * 1080 / frame.width))


def _ass_size(encoder: Path, work: Path, match: dict, deadline: float) -> tuple[int, int] | None:
    """Pillow em-size differs from libass Fontsize: measure the actual renderer."""
    from PIL import Image
    _, name, _, bold, italic = match["face"]
    text = match["text"].replace("\\", r"\u005c").replace("{", r"\{").replace("}", r"\}")
    ass = ("[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\n"
           "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
           "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
           "Alignment, MarginL, MarginR, MarginV, Encoding\n"
           f"Style: Probe,{name},100,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,"
           f"{-1 if bold else 0},{-1 if italic else 0},0,0,100,100,0,0,1,0,0,5,0,0,0,1\n"
           "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
           f"Dialogue: 0,0:00:00.00,0:00:01.00,Probe,,0,0,0,,{text}\n")
    with tempfile.TemporaryDirectory(prefix="caption_metrics_", dir=work) as temporary:
        folder = Path(temporary)
        (folder / "probe.ass").write_text(ass, encoding="utf-8-sig")
        subprocess.run([str(encoder), "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                        "color=black:s=540x960:r=1:d=1", "-vf", "ass=filename=probe.ass", "-frames:v", "1",
                        "-threads", "1", "probe.png"], cwd=folder, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True,
                       timeout=max(.1, min(10, deadline - time.monotonic())),
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        with Image.open(folder / "probe.png") as rendered:
            bbox = rendered.convert("L").point(lambda value: 255 if value >= 180 else 0).getbbox()
    if bbox is None or bbox[3] <= bbox[1] or bbox[2] <= bbox[0]:
        return None
    box = match["box"]
    size = 100 * (box[3] - box[1]) / (bbox[3] - bbox[1])
    horizontal = (box[2] - box[0]) / ((bbox[2] - bbox[0]) * size / 100) * 100
    return max(20, min(240, round(size))), max(60, min(150, round(horizontal)))


def estimate_style(root: Path, reference: Path, first_seconds: float, work: Path, caption: str) -> dict:
    """Find the closest tested font, or return a visibly identified fallback."""
    deadline = time.monotonic() + TIME_BUDGET
    try:
        from PIL import Image
    except ImportError:
        return _fallback("Leitor local de imagens indisponível.")
    try:
        if (isinstance(first_seconds, bool) or not isinstance(first_seconds, (int, float))
                or not math.isfinite(first_seconds) or first_seconds <= 0):
            return _fallback("Intervalo inicial inválido.")
        if not isinstance(caption, str) or not 1 <= len(caption) <= 240:
            return _fallback("Informe a frase curta que aparece na referência.")
        caption = caption.replace(" / ", "\n")
        lines = [" ".join(''.join(char for char in line if ord(char) <= 0xFFFF
                                 and unicodedata.category(char) not in {"So", "Cf"}
                                 and char != '\ufe0f').split()) for line in caption.splitlines()]
        lines = [line for line in lines if len(re.sub(r"\W", "", line)) >= 3][:3]
        if not lines:
            return _fallback("A frase não contém texto suficiente para comparar fontes.")
        reference = Path(reference).resolve(strict=True)
        if not reference.is_file():
            return _fallback("Referência local indisponível.")
        original = reference.stat()
        encoder = Path(root) / "Ferramentas" / "ffmpeg" / "ffmpeg.exe"
        font_root = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        faces = [(str(font_root / filename), *data) for filename, *data in FACES if (font_root / filename.partition("#")[0]).is_file()]
        if len(faces) < 2 or not encoder.is_file():
            return _fallback("Fontes ou FFmpeg locais indisponíveis.")
        work = Path(work)
        work.mkdir(parents=True, exist_ok=True)
        matches = []
        span = min(3.0, float(first_seconds))
        with tempfile.TemporaryDirectory(prefix="caption_style_", dir=work) as temporary:
            for index, fraction in enumerate((.18, .43, .72)):
                if time.monotonic() >= deadline - 2:
                    break
                at = max(0.0, min(span - .02, span * fraction))
                target = Path(temporary) / f"frame_{index}.png"
                subprocess.run([str(encoder), "-nostdin", "-v", "error", "-y", "-ss", f"{at:.6f}",
                                "-i", str(reference), "-frames:v", "1", "-an", "-sn", "-dn",
                                "-vf", f"scale={ANALYSIS_WIDTH}:-2,setsar=1", "-threads", "1", str(target)],
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               timeout=max(.1, min(15, deadline - time.monotonic())),
                               check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                with Image.open(target) as loaded:
                    frame = loaded.convert("RGB")
                match = _match(frame, lines, faces, deadline)
                if (match is None or match["score"] < .54) and time.monotonic() < deadline - 2:
                    bright_match = _match(frame, lines, faces, deadline, bright=True)
                    if bright_match is not None and (match is None or bright_match["score"] > match["score"]):
                        match = bright_match
                if match is not None:
                    matches.append((match, frame))
        if not matches:
            return _fallback("Não encontrei a frase em pixels claros com borda escura.")
        match, frame = max(matches, key=lambda item: item[0]["score"])
        score = match["score"]
        family_scores = match["family_scores"]
        margin = abs(family_scores.get("serif", 0) - family_scores.get("sans", 0))
        if score < .54:
            return _fallback("A frase fornecida não teve correspondência visual suficiente.")
        path, name, family, bold, italic = match["face"]
        primary, outline, edge = _colors_and_edge(frame, match)
        center = _caption_center(match, frame.size)
        try:
            calibrated = ((round(match["size"] * 1080 / frame.width / .86), match["scale_x"]) if name in DRAWN_FONTS
                          else _ass_size(encoder, work, match, deadline))
        except (OSError, ValueError, subprocess.SubprocessError):
            calibrated = None
        size = calibrated[0] if calibrated else max(20, min(240, round(match["size"] * 1080 / frame.width)))
        scale_x = calibrated[1] if calibrated else match["scale_x"]
        current = reference.stat()
        if (current.st_size, current.st_mtime_ns) != (original.st_size, original.st_mtime_ns):
            return _fallback("A referência mudou durante a análise.")
        return {"font": name, "size1080": size,
                "bold": bold, "italic": italic, "primary_rgb": primary, "outline_rgb": outline,
                "outline1080": round(edge, 1), "shadow1080": 0.0, "scale_x": scale_x,
                "size_calibrated": calibrated is not None,
                "center1080": center, "position_confident": center is not None,
                "confidence": round(min(.95, max(.05, (score - .4) / .5) * min(1, .75 + margin * 3)), 3),
                "family": family if margin >= .018 else "unknown", "method": "raster-match",
                "approximate": True, "match_score": round(score, 3), "family_margin": round(margin, 3),
                "frames_matched": len(matches), "reason": "Fonte local com forma raster mais próxima; nome original não confirmado."}
    except (OSError, ValueError, TypeError, RuntimeError, subprocess.SubprocessError):
        return _fallback("Não foi possível medir o estilo com confiança neste processamento.")
