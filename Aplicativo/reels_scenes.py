"""Local PySceneDetect worker for a normalized reference video.

Tested with scenedetect-headless==0.7.3. The host prepares an autorotated,
30-fps SDR sample with FFmpeg before calling this script:
    python reels_scenes.py normalized.mp4 [maximum_seconds]
Prints one JSON result, or null with exit code 1 on a tool/configuration error.
No network, model download, browser action, audio processing or video export.
"""

from __future__ import annotations

import contextlib
import json
import logging
import math
from pathlib import Path
import sys


MAX_ANALYSIS_SECONDS = 120.0
TESTED_VERSION = "0.7.3"


def analyze(path: Path, limit: float = MAX_ANALYSIS_SECONDS) -> dict:
    from scenedetect import SceneManager, open_video, __version__
    from scenedetect.detectors import AdaptiveDetector

    logging.getLogger("scenedetect").setLevel(logging.ERROR)
    video = open_video(str(path), backend="opencv")
    try:
        fps = float(video.frame_rate)
        if not math.isfinite(fps) or fps <= 0:
            raise ValueError("Taxa de quadros da amostra invalida.")
        manager = SceneManager()
        manager.add_detector(AdaptiveDetector(
            adaptive_threshold=3.0, min_scene_len=max(1, round(fps * 0.2)),
            window_width=2, min_content_val=15.0,
        ))
        decoded = manager.detect_scenes(video=video, end_time=float(limit), show_progress=False)
        if decoded <= 0:
            raise ValueError("A amostra nao contem quadros que possam ser lidos.")
        found = manager.get_scene_list(start_in_scene=True)
        end = min(limit, found[-1][1].get_seconds() if found else decoded / fps)
        if not math.isfinite(end) or end <= 0:
            raise ValueError("Duracao detectada invalida.")
        cuts = sorted({round(start.get_seconds(), 6) for start, _ in found if 0 < start.get_seconds() < end})
        boundaries = [0.0, *cuts, end]
        scenes = [[round(start, 6), round(stop, 6)] for start, stop in zip(boundaries, boundaries[1:])]
        width, height = video.frame_size
        return {"method": "adaptive", "version": str(__version__), "fps": fps,
                "analyzed_seconds": round(end, 6), "cuts": cuts, "scenes": scenes,
                "width": int(width), "height": int(height)}
    finally:
        video.close()


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    result, code = None, 0
    try:
        if not 1 <= len(args) <= 2:
            raise ValueError("Uso: reels_scenes.py amostra_normalizada.mp4 [limite_em_segundos]")
        if args[0].startswith("\\\\"):
            raise ValueError("Use uma amostra local.")
        path = Path(args[0]).resolve(strict=True)
        if not path.is_file() or str(path).startswith("\\\\"):
            raise ValueError("Amostra local nao encontrada.")
        limit = float(args[1]) if len(args) == 2 else MAX_ANALYSIS_SECONDS
        if not math.isfinite(limit) or not 0 < limit <= MAX_ANALYSIS_SECONDS:
            raise ValueError("O limite de analise deve estar entre 0 e 120 segundos.")
        with contextlib.redirect_stdout(sys.stderr):
            result = analyze(path, limit)
    except Exception as exc:
        code = 1
        detail = " ".join(str(exc).split())[:700]
        print(f"Analise de cenas indisponivel: {detail}", file=sys.stderr)
    print(json.dumps(result, allow_nan=False, separators=(",", ":")))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
