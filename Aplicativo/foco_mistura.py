"""O som do jogo e o da voz guardados separados dentro do vídeo, e a mudança do volume de cada um. Sem tela.

O vídeo leva três sons: o primeiro é a mistura, que toca em qualquer programa; os outros dois são o jogo e a voz sozinhos.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import foco_gravar as motor

GAME, VOICE = "Som do jogo", "Minha voz"
AAC = ["-c:a", "aac", "-b:a", "192k"]


def labels(first: int = 1) -> list[str]:
    """Nomes dos sons separados, e a mistura como o som que toca."""
    return [f"-metadata:s:a:{first}", f"handler_name={GAME}", f"-metadata:s:a:{first + 1}", f"handler_name={VOICE}",
            "-disposition:a:0", "default", "-disposition:a:1", "0", "-disposition:a:2", "0"]


def has(root: Path, path: Path) -> bool:
    """Este vídeo tem o jogo e a voz separados?"""
    try:
        facts = json.loads(motor._call([motor._tool(root, "ffprobe"), "-v", "error", "-select_streams", "a", "-show_entries",
                                        "stream_tags=handler_name", "-of", "json", path], timeout=20))
        return [stream.get("tags", {}).get("handler_name") for stream in facts["streams"]][1:] == [GAME, VOICE]
    except (motor.FocoError, OSError, ValueError, KeyError, motor.subprocess.SubprocessError):
        return False


def prepare(root: Path, path: Path, game: int, voice: int) -> Path:
    """Arquivo novo, ao lado do original, com a mistura refeita. A imagem e os sons separados são copiados sem mudar nada."""
    path = Path(path)
    made = path.with_name(path.name + ".som.parcial")
    mix = (f"[0:a:1]volume={game / 100:.2f}[a];[0:a:2]volume={voice / 100:.2f}[b];"
           "[a][b]amix=inputs=2:normalize=0:duration=longest,alimiter=limit=0.97:level=0:latency=1[m]")
    try:
        motor._call([motor._tool(root), "-v", "error", "-nostdin", "-i", path, "-filter_complex", mix, "-map", "0:v:0", "-map", "[m]",
                     "-map", "0:a:1", "-map", "0:a:2", "-c", "copy", "-c:a:0", "aac", "-b:a:0", "192k", *labels(), "-map_metadata", "-1",
                     "-movflags", "+faststart", "-f", "mp4", "-y", made], timeout=1800)
        if not has(root, made):
            raise motor.FocoError("Não consegui mudar o som. O vídeo continua como estava.")
    except BaseException:
        made.unlink(missing_ok=True)
        raise
    return made


def swap(made: Path, path: Path) -> bool:
    """Troca o vídeo pelo de som novo. Falso enquanto outro programa estiver com ele aberto."""
    try:
        os.replace(made, path)
        return True
    except OSError:
        return False
