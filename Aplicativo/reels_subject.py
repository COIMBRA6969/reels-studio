"""Optional, local face position helper for stable video framing.

Usage: python reels_subject.py ffmpeg.exe video model.tflite start duration
Stdout is exactly one JSON object {"x": ..., "y": ...}, or null. Coordinates
refer to the complete, autorotated image. No identity recognition, image
uploads, downloads, image files, or model downloads are performed.
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass, field
import json
import math
from pathlib import Path
import statistics
import subprocess
import sys
import time


MAX_SIDE = 640
MAX_SAMPLES = 13
TOTAL_BUDGET = 35.0
MIN_SCORE = 0.65


@dataclass(frozen=True)
class Face:
    x: float
    y: float
    width: float
    height: float
    score: float

    @property
    def area(self) -> float:
        return self.width * self.height


@dataclass
class Track:
    observations: list[tuple[int, Face]] = field(default_factory=list)


def _run(command: list[str], timeout: float) -> bytes:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, timeout=timeout, creationflags=flags)
    if result.returncode:
        raise RuntimeError(result.stderr.decode("utf-8", "replace")[-1200:])
    return result.stdout


def _local_file(text: str) -> Path:
    if str(text).startswith("\\\\"):
        raise ValueError("Use arquivos locais para o enquadramento por rosto.")
    path = Path(text).resolve(strict=True)
    if not path.is_file() or str(path).startswith("\\\\"):
        raise ValueError("Arquivo local nao encontrado.")
    return path


def _color_filter(ffmpeg: Path, video: Path) -> str:
    """Tone-map only detector samples when an HDR transfer is identified."""
    inspector = ffmpeg.with_name("ffprobe.exe" if sys.platform == "win32" else "ffprobe")
    if not inspector.is_file():
        return "null"
    try:
        raw = _run([str(inspector), "-v", "error", "-protocol_whitelist", "file,pipe",
                    "-select_streams", "v:0", "-show_entries",
                    "stream=color_transfer,color_primaries,color_space,color_range", "-of", "json", str(video)], 8)
        info = json.loads(raw)["streams"][0]
        transfer = info.get("color_transfer")
        if transfer not in {"smpte2084", "arib-std-b67"}:
            return "null"
        primary = "bt709" if info.get("color_primaries") == "bt709" else "bt2020"
        matrix = "bt709" if info.get("color_space") == "bt709" else "bt2020nc"
        color_range = "full" if info.get("color_range") in {"pc", "jpeg"} else "limited"
        return (f"zscale=pin={primary}:tin={transfer}:min={matrix}:rin={color_range}:"
                "p=bt709:t=linear:m=gbr:r=full:npl=100,format=gbrpf32le,"
                "tonemap=tonemap=hable:desat=0,"
                "zscale=pin=bt709:tin=linear:min=gbr:rin=full:p=bt709:t=bt709:m=bt709:r=limited,"
                "format=yuv420p")
    except (OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError, RuntimeError):
        return "null"


def read_ppm(data: bytes) -> tuple[int, int, bytes]:
    """Parse one FFmpeg P6 frame without Pillow/OpenCV or image files."""
    position = 0

    def token() -> bytes:
        nonlocal position
        while position < len(data):
            if data[position:position + 1] in b" \t\r\n":
                position += 1
            elif data[position:position + 1] == b"#":
                end = data.find(b"\n", position)
                if end < 0:
                    raise ValueError("Cabecalho PPM incompleto.")
                position = end + 1
            else:
                break
        start = position
        while position < len(data) and data[position:position + 1] not in b" \t\r\n":
            position += 1
        return data[start:position]

    if token() != b"P6":
        raise ValueError("FFmpeg nao retornou uma imagem RGB valida.")
    width, height, maximum = int(token()), int(token()), int(token())
    if maximum != 255 or not 1 <= width <= MAX_SIDE or not 1 <= height <= MAX_SIDE:
        raise ValueError("Dimensoes ou profundidade RGB inesperadas.")
    if data[position:position + 2] == b"\r\n":
        position += 2
    elif data[position:position + 1] in (b" ", b"\t", b"\r", b"\n"):
        position += 1
    else:
        raise ValueError("Separador PPM ausente.")
    pixels = data[position:]
    if len(pixels) != width * height * 3:
        raise ValueError("Imagem RGB incompleta.")
    return width, height, pixels


def sample_rgb(ffmpeg: Path, video: Path, at: float, conversion: str,
               timeout: float) -> tuple[int, int, bytes]:
    # Keep the entire image and correct non-square pixels using display aspect
    # ratio. FFmpeg's normal autorotate runs before this scale.
    filters = (
        f"{conversion},scale=w='if(gte(dar,1),{MAX_SIDE},max(2,trunc({MAX_SIDE}*dar/2)*2))':"
        f"h='if(gte(dar,1),max(2,trunc({MAX_SIDE}/dar/2)*2),{MAX_SIDE})',"
        "setsar=1,format=rgb24"
    )
    data = _run([str(ffmpeg), "-v", "error", "-nostdin", "-threads", "2", "-filter_threads", "2",
                 "-ss", f"{at:.6f}", "-protocol_whitelist", "file,pipe", "-i", str(video),
                 "-map", "0:V:0", "-an", "-sn", "-dn", "-vf", filters,
                 "-frames:v", "1", "-c:v", "ppm", "-f", "image2pipe", "pipe:1"], timeout)
    return read_ppm(data)


def faces_from_result(result, width: int, height: int) -> list[Face]:
    faces = []
    for detection in result.detections:
        score = max((float(category.score) for category in detection.categories), default=0.0)
        box = detection.bounding_box
        values = [float(box.origin_x), float(box.origin_y), float(box.width), float(box.height), score]
        if not all(math.isfinite(value) for value in values) or score < MIN_SCORE:
            continue
        x, y, box_width, box_height, _ = values
        if box_width <= 0 or box_height <= 0:
            continue
        left, top = max(0.0, x), max(0.0, y)
        right, bottom = min(float(width), x + box_width), min(float(height), y + box_height)
        if right <= left or bottom <= top or (right - left) * (bottom - top) < 0.65 * box_width * box_height:
            continue
        face = Face((left + right) / (2 * width), (top + bottom) / (2 * height),
                    (right - left) / width, (bottom - top) / height, score)
        if min(face.width, face.height) >= 0.045 and face.area >= 0.0035:
            faces.append(face)
    return faces


def _overlap(first: Face, second: Face) -> float:
    left = max(first.x - first.width / 2, second.x - second.width / 2)
    right = min(first.x + first.width / 2, second.x + second.width / 2)
    top = max(first.y - first.height / 2, second.y - second.height / 2)
    bottom = min(first.y + first.height / 2, second.y + second.height / 2)
    intersection = max(0.0, right - left) * max(0.0, bottom - top)
    return intersection / max(1e-12, first.area + second.area - intersection)


def detect_frame(detector, array, mp, np) -> list[Face]:
    """Use overlapping local windows to help short-range BlazeFace on wide takes.

    All boxes are mapped back to the full image before spatial suppression.
    This never crops, modifies or saves the actual video.
    """
    height, width = array.shape[:2]
    windows = [(0, 0, width, height)]
    small, large = min(width, height), max(width, height)
    if large > 1.25 * small:
        count = min(7, max(2, math.ceil((large - small) / (small * 0.7)) + 1))
        for position in sorted({round((large - small) * i / (count - 1)) for i in range(count)}):
            windows.append((position, 0, small, small) if width > height else (0, position, small, small))
    found = []
    for left, top, tile_width, tile_height in windows:
        tile = np.ascontiguousarray(array[top:top + tile_height, left:left + tile_width])
        result = detector.detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=tile))
        for face in faces_from_result(result, tile_width, tile_height):
            found.append(Face((left + face.x * tile_width) / width,
                              (top + face.y * tile_height) / height,
                              face.width * tile_width / width,
                              face.height * tile_height / height, face.score))
    accepted = []
    for face in sorted(found, key=lambda item: item.score * math.sqrt(item.area), reverse=True):
        if not any(_overlap(face, previous) >= 0.3 for previous in accepted):
            accepted.append(face)
    return accepted


def primary_center(samples: list[list[Face]]) -> dict[str, float] | None:
    """Associate spatial boxes, reject ambiguity, and take a robust median.

    These are short spatial tracks, not face identities or biometric templates.
    """
    if len(samples) < 2:
        return None
    tracks: list[Track] = []
    for frame, faces in enumerate(samples):
        edges = []
        for track_index, track in enumerate(tracks):
            last_frame, last = track.observations[-1]
            if frame - last_frame > 2:
                continue
            for face_index, face in enumerate(faces):
                ratio = face.area / last.area
                distance = math.hypot(face.x - last.x, face.y - last.y)
                limit = min(0.28, max(0.10, 1.1 * max(last.width, last.height, face.width, face.height)))
                if 0.35 <= ratio <= 2.85 and distance <= limit:
                    edges.append((distance + 0.05 * abs(math.log(ratio)), track_index, face_index))
        assigned_tracks, assigned_faces = set(), set()
        for _, track_index, face_index in sorted(edges):
            if track_index not in assigned_tracks and face_index not in assigned_faces:
                tracks[track_index].observations.append((frame, faces[face_index]))
                assigned_tracks.add(track_index)
                assigned_faces.add(face_index)
        for face_index, face in enumerate(faces):
            if face_index not in assigned_faces:
                tracks.append(Track([(frame, face)]))
    minimum = max(2, math.ceil(len(samples) * 0.55))
    candidates = []
    for track in tracks:
        observations = [face for _, face in track.observations]
        if len(observations) < minimum or statistics.median(face.score for face in observations) < 0.70:
            continue
        x = statistics.median(face.x for face in observations)
        y = statistics.median(face.y for face in observations)
        mad_x = statistics.median(abs(face.x - x) for face in observations)
        mad_y = statistics.median(abs(face.y - y) for face in observations)
        if mad_x > 0.12 or mad_y > 0.15:
            continue
        inliers = [face for face in observations
                   if abs(face.x - x) <= max(0.08, 3 * mad_x)
                   and abs(face.y - y) <= max(0.08, 3 * mad_y)]
        if len(inliers) < max(2, math.ceil(len(observations) * 0.65)):
            continue
        center = (statistics.median(face.x for face in inliers), statistics.median(face.y for face in inliers))
        mass = sum(math.sqrt(face.area) * face.score for face in inliers)
        candidates.append((mass, center))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    best_mass, (x, y) = candidates[0]
    if len(candidates) > 1 and candidates[1][0] >= 0.72 * best_mass:
        # Two comparably prominent stable faces do not provide a reliable main
        # subject. Center fallback is safer than averaging between them.
        return None
    return {"x": round(min(1.0, max(0.0, x)), 6), "y": round(min(1.0, max(0.0, y)), 6)}


def analyze(ffmpeg: Path, video: Path, model: Path, start: float, duration: float):
    # Imports are intentionally lazy so syntax/unit checks need no ML package.
    import numpy as np
    import mediapipe as mp
    from mediapipe.tasks import python
    from mediapipe.tasks.python import vision

    deadline = time.monotonic() + TOTAL_BUDGET
    conversion = _color_filter(ffmpeg, video)
    count = min(MAX_SAMPLES, max(3, math.ceil(duration / 2)))
    samples: list[list[Face]] = [[] for _ in range(count)]
    decoded = 0
    last_failure = ""
    options = vision.FaceDetectorOptions(
        base_options=python.BaseOptions(model_asset_path=str(model)),
        running_mode=vision.RunningMode.IMAGE,
        min_detection_confidence=MIN_SCORE,
        min_suppression_threshold=0.3,
    )
    with vision.FaceDetector.create_from_options(options) as detector:
        for index in range(count):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            at = start + duration * (index + 0.5) / count
            try:
                width, height, pixels = sample_rgb(ffmpeg, video, at, conversion, min(8.0, remaining))
                array = np.frombuffer(pixels, dtype=np.uint8).reshape(height, width, 3).copy()
                samples[index] = detect_frame(detector, array, mp, np)
                decoded += 1
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                last_failure = " ".join(str(exc).split())[:400]
                continue
    if not decoded:
        raise RuntimeError("Nao foi possivel analisar amostras locais. " + last_failure)
    return primary_center(samples)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    answer = None
    code = 0
    try:
        if len(args) != 5:
            raise ValueError("Uso: reels_subject.py ffmpeg.exe video model.tflite inicio duracao")
        ffmpeg, video, model = (_local_file(value) for value in args[:3])
        start, duration = float(args[3]), float(args[4])
        if not math.isfinite(start) or not math.isfinite(duration) or start < 0 or duration <= 0:
            raise ValueError("Inicio e duracao invalidos.")
        if model.suffix.lower() != ".tflite":
            raise ValueError("Use um modelo Face Detector .tflite local.")
        # Keep even incidental Python package output away from the JSON channel.
        with contextlib.redirect_stdout(sys.stderr):
            answer = analyze(ffmpeg, video, model, start, duration)
    except Exception as exc:
        code = 1
        detail = " ".join(str(exc).split())[:800]
        print(f"Enquadramento por rosto indisponivel: {detail}", file=sys.stderr)
    print(json.dumps(answer, allow_nan=False, separators=(",", ":")))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
