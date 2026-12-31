"""Câmera do Foco. Um FFmpeg só abre o aparelho: grava o quadradinho num MKV e devolve imagens pequenas para mostrar.

A câmera é guardada separada da tela e só entra no vídeo no final (``foco_marcas``). Por isso ela aparece também
quando a gravação é de um programa só, e a posição pode mudar no meio.
"""

from __future__ import annotations

from collections import deque
from pathlib import Path
import re
import subprocess
from threading import Event, Lock, Thread

import foco_gravar as motor

SIDE = 480  # lado da imagem guardada; a bolinha grande cabe nisso em Full HD
STAMPS = 15
SIZES = {"pequena": 0.20, "media": 0.28, "grande": 0.38}  # parte do lado menor do vídeo
SHAPES = ("bolinha", "quadrado")


def cameras(root: Path) -> list[tuple[str, str]]:
    """(código, nome) das câmeras ligadas. Só lista; não abre nenhuma."""
    try:
        done = subprocess.run([motor._tool(root), "-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"],
                              capture_output=True, stdin=subprocess.DEVNULL, timeout=15, creationflags=motor.NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return []
    return read_list(done.stderr.decode("utf-8", "replace"))


def read_list(text: str) -> list[tuple[str, str]]:
    found, name = [], ""
    for line in text.splitlines():
        device = re.search(r'\] "(.+)" \(([^)]*)\)\s*$', line)
        other = re.search(r'Alternative name "(.+)"', line)
        if device:
            name = device[1] if "video" in device[2] else ""
            if name:
                found.append((name, name))
        elif other and name:
            found[-1] = other[1], name  # duas câmeras iguais têm o mesmo nome; este código não se repete
            name = ""
    return found


def camera_input(device: str, attempt: int) -> list[str] | None:
    """Do mais leve para o que a câmera quiser; None quando acabam as tentativas."""
    modes = ["-video_size", "640x480", "-framerate", "30"], ["-video_size", "640x480"], [], []
    return ["-f", "dshow", "-rtbufsize", "64M", *modes[attempt], "-i", f"video={device}"] if attempt < len(modes) else None


def place(width: int, height: int, size: str, x: float, y: float) -> tuple[int, int, int]:
    """Canto esquerdo, topo e lado da câmera, sempre inteira dentro da imagem e em números pares."""
    side = max(32, round(min(width, height) * SIZES[size])) // 2 * 2
    edge = max(2, round(min(width, height) * 0.02))
    left = min(max(round(x * width - side / 2), edge), width - side - edge)
    top = min(max(round(y * height - side / 2), edge), height - side - edge)
    return left // 2 * 2, top // 2 * 2, side


_last: "Camera | None" = None  # o Windows só empresta a câmera para um de cada vez
_turn = Lock()


class Camera(Thread):
    """``frame`` é a imagem mais nova (RGB, ``side`` × ``side``). ``path`` None só mostra, sem guardar nada."""

    def __init__(self, root: Path, device: str, *, side: int, mirror: bool = True, path: Path | None = None):
        super().__init__(daemon=True)
        global _last
        self.root, self.device, self.side, self.mirror, self.path = Path(root), device, side, mirror, path
        self.frame: bytes | None = None
        self.count = 0  # quantas imagens já chegaram
        self.begin = 0.0  # qpc da primeira imagem do arquivo
        self.done, self.ready, self.over = Event(), Event(), Event()  # pedido para desligar, ligou, acabou
        self.process = None
        with _turn:
            self.before, _last = _last, self
        self.start()

    def command(self, source: list[str]) -> list[str]:
        flip = ",hflip" if self.mirror else ""
        square = f"[0:v]crop='trunc(min(iw,ih)/2)*2':'trunc(min(iw,ih)/2)*2'{flip}"
        small = f"fps=15,scale={self.side}:{self.side},format=rgb24[ver]"
        show = ["-map", "[ver]", "-f", "rawvideo", "pipe:1"]
        base = [motor._tool(self.root), "-hide_banner", "-loglevel", "warning", *source, "-filter_complex"]
        if self.path is None:
            return [*base, f"{square},{small}", *show]
        stamp = f"setpts='if(lt(N,{STAMPS}),PTS+0*print(RTCTIME,24)+0*print(T*1000000,24),PTS)'"
        return [*base, f"{square},{stamp},split[a][b];[a]scale={SIDE}:{SIDE}:out_color_matrix=bt709:out_range=tv,format=yuv420p[guarda];[b]{small}",
                "-map", "[guarda]", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "19", "-threads", "2", *motor._COLOUR, "-g", "60",
                "-fps_mode", "vfr", "-cluster_time_limit", "250", "-flush_packets", "1", "-f", "matroska", "-y", str(self.path), *show]

    def run(self) -> None:
        if self.before is not None:
            self.before.join(5)
            self.before = None
        attempt, bulk = 0, self.side * self.side * 3
        try:
            while not self.done.is_set() and not self.ready.is_set():
                source = camera_input(self.device, attempt)
                if source is None:
                    break
                attempt += 1
                offset = motor._clock_offset()
                self.process = motor._start(self.command(source), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                            stderr=subprocess.PIPE, bufsize=bulk)
                Thread(target=self.stamps, args=(self.process.stderr, offset), daemon=True).start()
                if self.done.is_set():
                    self.ask()
                while len(data := self.process.stdout.read(bulk)) == bulk:
                    self.frame = data
                    self.count += 1
                    if not self.done.is_set() and (self.path is None or self.begin):
                        self.ready.set()
                self.process.wait(5)
                if not self.ready.is_set():
                    self.done.wait(0.4)  # a câmera pode estar terminando de fechar em outro programa
        except (OSError, subprocess.SubprocessError):
            pass
        finally:
            if self.process is not None and self.process.poll() is None:
                self.process.kill()
            self.over.set()

    def stamps(self, pipe, offset: float) -> None:
        clock, moments = None, []
        for raw in pipe:
            match = re.match(r"\[Eval[^\]]*\] (-?\d+)\.", raw.decode("utf-8", "replace").strip())
            if match and clock is None:
                clock = int(match[1])
            elif match:
                moments.append((clock - int(match[1])) / 1e6)
                clock = None
                self.begin = min(moments) + offset

    def ask(self) -> None:
        try:
            self.process.stdin.write(b"q")
            self.process.stdin.flush()
        except (OSError, ValueError):
            pass

    def stop(self, *, wait: bool = True) -> None:
        """Desliga a câmera. Sem ``wait`` volta na hora e ela apaga logo em seguida."""
        self.done.set()
        if self.process is not None:
            self.ask()

        def finish() -> None:
            self.join(1.5)
            if self.is_alive() and self.process is not None:
                self.process.kill()
                self.join(3)

        finish() if wait else Thread(target=finish, daemon=True).start()
