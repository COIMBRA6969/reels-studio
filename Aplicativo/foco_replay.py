"""Salvar os últimos minutos: guarda a tela em pedacinhos, apaga os velhos sozinho e só monta o vídeo quando a pessoa pede.

Feito para pesar pouco: quem codifica é a placa de vídeo, o som vai direto para o disco, nada fica na memória e o vídeo
salvo é só copiado, sem codificar de novo. Por isso não tem câmera, zoom, cliques nem teclas.
"""
from __future__ import annotations

from dataclasses import asdict, replace
import json
import math
import os
from pathlib import Path
import shutil
from threading import Lock
import time

import foco_gravar as motor

PREFIX = "replay_"
PIECE = 4  # segundos de cada pedacinho de imagem
CHUNK = 10 * motor.RATE * 4  # bytes de cada pedacinho de som


class Ring:
    """Arquivo de som sem fim: escreve em pedaços e apaga os que já não servem."""

    def __init__(self, base: Path, keep: float):
        self.base, self.keep = base, math.ceil(keep * motor.RATE * 4 / CHUNK) + 2
        self.size, self.out, self.lock = 0, None, Lock()

    def file(self, number: int) -> Path:
        return self.base.with_name(f"{self.base.name}.{number:06}")

    def __enter__(self):
        return self

    def __exit__(self, *_error) -> None:
        with self.lock:
            if self.out is not None:
                self.out.close()
                self.out = None

    def write(self, data: bytes) -> None:
        with self.lock:
            view = memoryview(data)
            while view:
                number, spot = divmod(self.size, CHUNK)
                if self.out is None or not spot:
                    if self.out is not None:
                        self.out.close()
                    self.out = self.file(number).open("ab")
                    if number >= self.keep:
                        self.file(number - self.keep).unlink(missing_ok=True)
                part = view[:CHUNK - spot]
                self.out.write(part)
                self.size += len(part)
                view = view[len(part):]

    def flush(self) -> None:
        pass

    def copy(self, first: int, target: Path) -> int:
        """Copia do byte ``first`` até agora. Devolve onde a cópia começou de verdade."""
        with self.lock:
            if self.out is not None:
                self.out.flush()
            size = self.size
        numbers = [number for number in range(max(0, first) // CHUNK, math.ceil(size / CHUNK)) if self.file(number).is_file()]
        if not numbers:
            target.write_bytes(b"")
            return size
        begin = max(first, numbers[0] * CHUNK, 0)
        with target.open("wb") as out:
            for number in numbers:
                with self.file(number).open("rb") as source:
                    source.seek(max(0, begin - number * CHUNK))
                    out.write(source.read(max(0, min(size, (number + 1) * CHUNK) - max(begin, number * CHUNK))))
        return begin


class Sound(motor.Sound):
    safe = False  # não força o disco a cada 2 s: se o computador cair, não há o que salvar mesmo

    def __init__(self, path: Path, device: str | None, keep: float):
        super().__init__(path, device)
        self.ring = Ring(path, keep)

    def output(self):
        return self.ring


class Replay(motor.Recorder):
    """Grava sem parar e guarda só os últimos ``keep`` segundos."""

    prefix, awake = PREFIX, False  # não impede o computador de dormir

    def __init__(self, root: Path, source: motor.Source, options: motor.Options, keep: float):
        self.keep, self.swept = keep, 0.0
        quality = options.quality
        if quality == "maxima" and not motor.direct(root) and motor.encoder(root) == "libx264":  # sem placa que ajude, o processador não pode sofrer
            quality = motor.best_quality()
        super().__init__(root, source, replace(options, camera="", keys=False, zoom="nao", clicks=False, size="original", quality=quality))

    def new_sound(self, path: Path, device: str | None) -> motor.Sound:
        return Sound(path, device, self.keep + 2 * PIECE)

    def new_mouse(self, _path: Path):
        return None

    def command(self, piece: dict) -> list[str]:
        name = piece["video"][:3]
        made = motor.capture_command(self.root, self.source, self.options, self.folder / piece["video"], spare=self.spare, plain=self.plain)
        spot = len(made) - made[::-1].index("-cluster_time_limit") - 1
        return [*made[:spot], "-f", "segment", "-segment_format", "matroska", "-segment_time", str(PIECE), "-segment_format_options",
                "cluster_time_limit=250:flush_packets=1", "-segment_list", str(self.folder / f"{name}.csv"), "-segment_list_type", "csv",
                "-segment_list_size", "0", "-y", str(self.folder / f"{name}_%06d.mkv")]

    def look(self) -> str | None:
        if motor.qpc() - self.swept > 2 * PIECE:
            self.swept = motor.qpc()
            self.sweep()
        return super().look()

    def sweep(self) -> None:
        """Apaga os pedaços que já passaram do tempo guardado. Um pedaço só sai quando o seguinte também já ficou velho."""
        limit = time.time() - self.keep - 2 * PIECE
        files = sorted(self.folder.glob("[0-9][0-9][0-9]_*.mkv"))
        for old, following in zip(files, files[1:]):
            try:
                if following.stat().st_mtime >= limit:
                    break
                old.unlink()
            except OSError:
                break

    def starts(self, name: str) -> list[tuple[Path, float]]:
        """(pedaço, segundo em que começa) dos que ainda existem."""
        found, end = [], 0.0
        try:
            rows = (self.folder / f"{name}.csv").read_text("utf-8", "replace").splitlines()
        except OSError:
            rows = []
        for row in rows:
            parts = row.rsplit(",", 2)
            try:
                begin, end = float(parts[1]), float(parts[2])
            except (IndexError, ValueError):
                continue
            found.append((self.folder / Path(parts[0].strip('"')).name, begin))
        last = self.folder / f"{name}_{len(found):06}.mkv"  # o que ainda está sendo gravado
        return [(path, begin) for path, begin in (*found, (last, end)) if path.is_file()]

    def take(self, seconds: float) -> Path:
        """Separa os últimos segundos numa pasta de gravação comum, que ``finish`` sabe montar. A gravação continua."""
        now = motor.qpc()
        if self.state != "gravando" or not self.begin:
            raise motor.FocoError("Ainda não tem nada guardado. Espere um pouquinho e aperte de novo.")
        name = motor.new_name()
        folder = self.root / "Temp" / f"{motor.PREFIX}{name}"
        folder.mkdir(parents=True)
        try:
            pieces = []
            for number, entry in enumerate(list(self.data["trechos"]), 1):
                if "inicio" not in entry:
                    continue
                files = self.starts(f"{number:03}")
                live = "fim" not in entry
                end = now if live else entry["fim"]
                chosen = [(path, begin) for index, (path, begin) in enumerate(files)
                          if (entry["inicio"] + files[index + 1][1] if index + 1 < len(files) else end) > now - seconds]
                if not chosen:
                    continue
                video = folder / f"{number:03}.mkv"
                rows = ["ffconcat version 1.0"]
                for index, (path, begin) in enumerate(chosen):
                    copy = folder / f"p{number:03}_{index:06}.mkv"
                    shutil.copyfile(path, copy)
                    rows.append(f"file '{copy.name}'")
                    if index + 1 < len(chosen):
                        rows.append(f"duration {chosen[index + 1][1] - begin:.6f}")
                listing = folder / f"p{number:03}.txt"
                listing.write_text("\n".join(rows) + "\n", encoding="utf-8")
                motor._call([motor._tool(self.root), "-v", "error", "-nostdin", "-f", "concat", "-i", listing, "-c", "copy", "-y", video],
                            timeout=600)
                listing.unlink()
                for copy in folder.glob(f"p{number:03}_*.mkv"):
                    copy.unlink()
                start = entry["inicio"] + chosen[0][1]
                sounds = {}
                for kind, sound in entry["som"].items():
                    ring = self.rings.get(sound["arquivo"])
                    if ring is None:
                        continue
                    first = max(0, round((start - 1 - sound["inicio"]) * motor.RATE)) * 4
                    first = ring.copy(first, folder / sound["arquivo"])
                    sounds[kind] = {"arquivo": sound["arquivo"], "inicio": sound["inicio"] + first / 4 / motor.RATE}
                (folder / entry["mouse"]).write_text("", encoding="ascii")
                pieces.append({"video": video.name, "som": sounds, "mouse": entry["mouse"], "inicio": start, "fim": end, "ao_vivo": live})
            if not pieces:
                raise motor.FocoError("Ainda não tem nada guardado. Espere um pouquinho e aperte de novo.")
            motor._save(folder, {"nome": name, "fonte": asdict(self.source), "ajustes": asdict(self.options), "trechos": pieces})
            return folder
        except BaseException:
            shutil.rmtree(folder, ignore_errors=True)
            raise


def sweep_leftovers(root: Path) -> None:
    """Pastas que sobraram de uma queda. Só pode existir um Foco aberto, então nenhuma está em uso."""
    for folder in (Path(root) / "Temp").glob(PREFIX + "Foco-*"):
        if folder.is_dir():
            shutil.rmtree(folder, ignore_errors=True)
