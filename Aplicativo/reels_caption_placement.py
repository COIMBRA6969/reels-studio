"""Local opening-caption placement on a centered 1080x1920 photo cover.

Coordinates are the CENTER of the text block, matching ASS Alignment=5.
The caller supplies final line breaks, the same font/size/ScaleX used by ASS, and
preferably lines no wider than 900 pixels (90-pixel horizontal margins).
No downloads, image uploads, account access, model downloads or identity
recognition. MediaPipe is optional; contrast/texture scoring always works
with the Pillow dependency already used by the photo reader.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile


WIDTH, HEIGHT = 1080, 1920
SAFE_LEFT, SAFE_RIGHT = 54, 1026
SAFE_TOP, SAFE_BOTTOM = 170, 1660
FACE_TIMEOUT = 22.0
MAX_FACES = 32


def _number(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def _font(font: str, size: int):
    from PIL import ImageFont

    windows = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    aliases = {"arial": "arial.ttf", "arial bold": "arialbd.ttf", "arial black": "ariblk.ttf",
               "arialblack": "ariblk.ttf", "georgia": "georgia.ttf", "georgia bold": "georgiab.ttf",
               "times new roman": "times.ttf", "times new roman bold": "timesbd.ttf",
               "impact": "impact.ttf", "verdana": "verdana.ttf", "verdana bold": "verdanab.ttf",
               "tahoma": "tahoma.ttf", "trebuchet ms": "trebuc.ttf", "segoe ui": "segoeui.ttf",
               "calibri": "calibri.ttf", "montserrat": "Montserrat-Regular.ttf"}
    supplied = str(font).strip()
    if supplied.casefold().startswith("bahnschrift"):
        from reels_caption_style import load_face
        with contextlib.suppress(OSError, ValueError):
            return load_face(f"{windows / 'bahnschrift.ttf'}#700,{75 if 'condensed' in supplied.casefold() else 100}", size)
    candidates = [supplied, supplied + ".ttf", str(windows / aliases.get(supplied.casefold(), supplied)),
                  str(windows / "arial.ttf"), "DejaVuSans.ttf"]
    for candidate in candidates:
        if not candidate or candidate.startswith("\\\\"):
            continue
        try:
            return ImageFont.truetype(candidate, size)
        except (OSError, ValueError):
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _text_box(font: str, size: int, lines: list[str], scale_x: int = 100) -> tuple[int, int]:
    """Conservative ASS block extent, including outline/shadow breathing room."""
    from PIL import ImageDraw, Image

    if type(scale_x) is not int or not 1 <= scale_x <= 1000:
        raise ValueError("A escala horizontal da legenda precisa estar entre 1 e 1000 por cento.")
    from reels_caption_style import DRAWN_FONTS, WORD_SPACE, draw_words
    drawn = font in DRAWN_FONTS
    if drawn:  # mesmas medidas de reels_emoji_render
        size = round(size * .86)
    face = _font(font, size)
    draw = ImageDraw.Draw(Image.new("L", (1, 1)))
    maximum, count = 0.0, 0
    # Normally lines are already wrapped by the caller. If not, estimate the
    # additional height of ASS's automatic wrapping without changing the text.
    for line in lines:
        width = draw_words(None, (0, 0), line, face, space=WORD_SPACE) if drawn else draw.textlength(line or " ", font=face)
        measured = float(width) * scale_x / 100.0
        maximum = max(maximum, min(900.0, measured))
        count += max(1, math.ceil(measured / 900.0))
    try:
        ascent, descent = face.getmetrics()
        pitch = max(size * 1.26, ascent + descent)
    except AttributeError:
        pitch = size * 1.35
    return (min(SAFE_RIGHT - SAFE_LEFT, max(32, math.ceil(maximum * 1.04 + 28))),
            min(SAFE_BOTTOM - SAFE_TOP, max(32, math.ceil(count * pitch * 1.06 + 28))))


def _cover(photo: Path):
    """Same central cover geometry as scale=increase,crop=1080:1920.

    Cropping before resizing avoids creating enormous intermediate images for
    panoramic photos. Source decoding, EXIF orientation and ICC conversion are
    shared with the actual photo renderer.
    """
    from PIL import Image
    from reels_photos import read_photo

    with read_photo(photo, max_edge=4096) as source:
        width, height = source.size
        if width * HEIGHT > height * WIDTH:
            visible = height * WIDTH / HEIGHT
            left = (width - visible) / 2
            box = (left, 0.0, left + visible, float(height))
        else:
            visible = width * HEIGHT / WIDTH
            top = (height - visible) / 2
            box = (0.0, top, float(width), top + visible)
        return source.resize((WIDTH, HEIGHT), Image.Resampling.LANCZOS, box=box)


def _box(position: tuple[int, int], size: tuple[int, int]) -> tuple[float, float, float, float]:
    x, y = position
    width, height = size
    return x - width / 2, y - height / 2, x + width / 2, y + height / 2


def _protected_faces(faces) -> list[tuple[float, float, float, float]]:
    """Expand all face boxes, not just the most prominent face."""
    protected = []
    for box in list(faces)[:MAX_FACES]:
        if not isinstance(box, (list, tuple)) or len(box) != 4 or not all(_number(x) for x in box):
            continue
        left, top, right, bottom = map(float, box)
        if not 0 <= left < right <= WIDTH or not 0 <= top < bottom <= HEIGHT:
            continue
        horizontal = max(40.0, (right - left) * 0.18)
        vertical = max(40.0, (bottom - top) * 0.18)
        protected.append((max(0.0, left - horizontal), max(0.0, top - vertical),
                          min(float(WIDTH), right + horizontal), min(float(HEIGHT), bottom + vertical)))
    return protected


def _intersection(first, second) -> float:
    return max(0.0, min(first[2], second[2]) - max(first[0], second[0])) * \
        max(0.0, min(first[3], second[3]) - max(first[1], second[1]))


def _clamp(position, size) -> tuple[int, int]:
    width, height = size
    x = min(SAFE_RIGHT - width / 2, max(SAFE_LEFT + width / 2, float(position[0])))
    y = min(SAFE_BOTTOM - height / 2, max(SAFE_TOP + height / 2, float(position[1])))
    return round(x), round(y)


def _candidate_positions(size, preferred, faces) -> list[tuple[int, int]]:
    width, height = size
    y_values = [preferred[1], HEIGHT * 0.24, HEIGHT * 0.34, HEIGHT * 0.44,
                HEIGHT * 0.54, HEIGHT * 0.64, HEIGHT * 0.74,
                SAFE_TOP + height / 2, SAFE_BOTTOM - height / 2]
    x_values = [preferred[0], WIDTH / 2]
    for left, top, right, bottom in faces:
        y_values.extend([top - height / 2 - 12, bottom + height / 2 + 12])
        # Horizontal alternatives help small blocks beside a face. Large
        # caption blocks naturally clamp back toward the central column.
        x_values.extend([left - width / 2 - 12, right + width / 2 + 12])
    positions = [_clamp(preferred, size)]
    positions.extend(_clamp((x, y), size) for y in y_values for x in x_values)
    return list(dict.fromkeys(positions))


def _choose_position(image, box_size: tuple[int, int], preferred: tuple[int, int], faces,
                     keep: bool = False) -> tuple[int, int]:
    """Pure image scorer; faces are final-cover pixel rectangles (LTRB)."""
    from PIL import Image, ImageFilter, ImageStat

    if image.size != (WIDTH, HEIGHT):
        raise ValueError("A análise da legenda precisa de uma imagem 1080x1920.")
    if (not isinstance(box_size, (tuple, list)) or len(box_size) != 2
            or any(not _number(x) or x <= 0 for x in box_size)):
        raise ValueError("O tamanho do bloco da legenda é inválido.")
    size = (min(SAFE_RIGHT - SAFE_LEFT, int(math.ceil(box_size[0]))),
            min(SAFE_BOTTOM - SAFE_TOP, int(math.ceil(box_size[1]))))
    preferred = _clamp(preferred, size)
    protected = _protected_faces(faces)
    gray = image.convert("L").resize((270, 480), Image.Resampling.BILINEAR)
    edges = gray.filter(ImageFilter.FIND_EDGES)

    def metrics(position):
        rectangle = _box(position, size)
        overlaps = [_intersection(rectangle, face) for face in protected]
        # Zero overlap wins absolutely whenever any safe candidate exists.
        covered = sum(overlap / max(1.0, (face[2] - face[0]) * (face[3] - face[1]))
                      for overlap, face in zip(overlaps, protected))
        small = (max(0, int(rectangle[0] / 4)), max(0, int(rectangle[1] / 4)),
                 min(270, int(math.ceil(rectangle[2] / 4))), min(480, int(math.ceil(rectangle[3] / 4))))
        stats = ImageStat.Stat(gray.crop(small))
        edge_mean = ImageStat.Stat(edges.crop(small)).mean[0]
        # Prefer quiet, darker areas for white lettering with a dark outline;
        # high-frequency texture and strong local variation reduce readability.
        texture = (0.62 * min(1.0, edge_mean / 150.0)
                   + 0.25 * min(1.0, stats.stddev[0] / 90.0)
                   + 0.13 * stats.mean[0] / 255.0)
        distance = math.hypot((position[0] - preferred[0]) / WIDTH,
                              (position[1] - preferred[1]) / HEIGHT)
        return covered, texture, distance

    initial = metrics(preferred)
    if initial[0] == 0 and (keep or initial[1] <= 0.40):
        return preferred
    candidates = _candidate_positions(size, preferred, protected)
    measured = [(position, metrics(position)) for position in candidates]
    unobstructed = [item for item in measured if item[1][0] == 0]
    if unobstructed:
        # A small visual improvement should not move an established style far
        # across the frame. Faces, however, were already handled as a hard rule.
        return min(unobstructed, key=lambda item: (item[1][1] + 0.22 * item[1][2], item[1][2]))[0]
    # A close-up may fill every safe text region. Choose the least obstruction;
    # never claim that detection guarantees a completely empty area.
    return min(measured, key=lambda item: (item[1][0], item[1][1] + 0.22 * item[1][2]))[0]


def _face_boxes(root: Path, photo: Path, work: Path) -> list[tuple[float, float, float, float]]:
    """Detect the already covered PNG sample (max 640px); return final pixel LTRB."""
    python = Path(root) / "Ferramentas" / "plugins" / "subject" / "Scripts" / "python.exe"
    model = Path(root) / "Modelos" / "blaze_face_short_range.tflite"
    if not python.is_file() or not model.is_file():
        return []
    environment = os.environ.copy()
    environment.update(TF_CPP_MIN_LOG_LEVEL="3", OMP_NUM_THREADS="2", OPENBLAS_NUM_THREADS="2",
                       PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
    command = [str(python), str(Path(__file__).resolve()), "--detect-faces", str(photo), str(model)]
    try:
        result = subprocess.run(command, cwd=work, env=environment, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=FACE_TIMEOUT,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode or len(result.stdout) > 65536:
            return []
        boxes = json.loads(result.stdout)
        if not isinstance(boxes, list) or len(boxes) > MAX_FACES:
            return []
        answer = []
        for box in boxes:
            if (not isinstance(box, list) or len(box) != 4 or not all(_number(x) for x in box)
                    or not 0 <= box[0] < box[2] <= 1 or not 0 <= box[1] < box[3] <= 1):
                continue
            answer.append((box[0] * WIDTH, box[1] * HEIGHT, box[2] * WIDTH, box[3] * HEIGHT))
        return answer
    except (OSError, ValueError, subprocess.SubprocessError):
        return []


def place_caption(root: Path, photo: Path, work: Path, *, font: str, size: int,
                  lines: list[str], preferred: tuple[int, int], scale_x: int = 100, keep: bool = False) -> tuple[int, int]:
    """Choose a centered ASS anchor, keeping the preferred location when usable.

    photo may be the normalized original-aspect PNG or an already covered
    portrait. scale_x is ASS's horizontal percentage, defaulting to 100.
    Temporary detector samples live only below work and are removed
    before return. A missing/unavailable detector falls back to local texture
    and contrast; it does not imply that the photo contains no faces.
    """
    if (not isinstance(font, str) or not font.strip() or type(size) is not int or not 8 <= size <= 300
            or type(scale_x) is not int or not 1 <= scale_x <= 1000
            or not isinstance(lines, list) or len(lines) > 12
            or any(not isinstance(line, str) for line in lines) or sum(map(len, lines)) > 2000
            or not isinstance(preferred, (tuple, list)) or len(preferred) != 2
            or not all(_number(value) for value in preferred)):
        raise ValueError("Confira fonte, tamanho, linhas e posição da legenda.")
    root, photo, work = Path(root), Path(photo), Path(work)
    if any(str(path).startswith("\\\\") for path in (root, photo, work)):
        raise ValueError("Use arquivos locais para posicionar a legenda.")
    if not lines or not any(line.strip() for line in lines):
        return _clamp(preferred, (32, 32))
    work.mkdir(parents=True, exist_ok=True)
    size_box = _text_box(font, size, lines, scale_x=scale_x)
    with _cover(photo) as image:
        with tempfile.TemporaryDirectory(prefix="caption_placement_", dir=work) as temporary:
            scratch = Path(temporary)
            sample = scratch / "cover.png"
            # The detector sees the final crop, not faces removed by the crop.
            small = image.copy()
            small.thumbnail((640, 640))
            try:
                small.save(sample, format="PNG", compress_level=1)
            finally:
                small.close()
            faces = _face_boxes(root, sample, scratch)
            return _choose_position(image, size_box, preferred, faces, keep)


def _detect_faces(photo: Path, model: Path):
    from PIL import Image
    import mediapipe as mp
    import numpy as np
    from mediapipe.tasks import python
    from mediapipe.tasks.python import vision
    from reels_subject import detect_frame, MIN_SCORE

    with Image.open(photo, formats=["PNG"]) as source:
        if source.width * source.height > 640 * 640:
            raise ValueError("Amostra do detector excede o limite.")
        image = np.asarray(source.convert("RGB"), dtype=np.uint8).copy()
    options = vision.FaceDetectorOptions(
        base_options=python.BaseOptions(model_asset_path=str(model), delegate=python.BaseOptions.Delegate.CPU),
        running_mode=vision.RunningMode.IMAGE, min_detection_confidence=MIN_SCORE,
        min_suppression_threshold=0.3,
    )
    with vision.FaceDetector.create_from_options(options) as detector:
        faces = detect_frame(detector, image, mp, np)
    return [[max(0.0, face.x - face.width / 2), max(0.0, face.y - face.height / 2),
             min(1.0, face.x + face.width / 2), min(1.0, face.y + face.height / 2)]
            for face in faces[:MAX_FACES]]


def _main() -> int:
    if len(sys.argv) != 4 or sys.argv[1] != "--detect-faces":
        return 2
    answer, code = [], 0
    try:
        photo, model = Path(sys.argv[2]).resolve(strict=True), Path(sys.argv[3]).resolve(strict=True)
        if any(str(path).startswith("\\\\") or not path.is_file() for path in (photo, model)):
            raise ValueError("O detector usa somente arquivos locais.")
        with contextlib.redirect_stdout(sys.stderr):
            answer = _detect_faces(photo, model)
    except Exception:
        code = 1
    print(json.dumps(answer, allow_nan=False, separators=(",", ":")))
    return code


if __name__ == "__main__":
    raise SystemExit(_main())
