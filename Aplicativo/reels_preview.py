"""Player local Tk/FFmpeg com audio WinMM e marcacao de trecho, sem dependencias.

O audio PCM temporario e reproduzido pelo Windows; seu relogio dirige os
quadros de video. O buffer tem seis quadros e a previa roda a 15 fps.
"""

from __future__ import annotations

import contextlib
import ctypes
from dataclasses import dataclass
import importlib.util
import json
import math
import os
from pathlib import Path
from queue import Empty, Full, Queue
import subprocess
import sys
import tempfile
from threading import Event, Lock, Thread
import time
import tkinter as tk
from tkinter import messagebox, ttk
from uuid import uuid4

import reels_sheet
import reels_theme as theme


PREVIEW_FPS = 15


def _seconds(value: float) -> str:
    centis = max(0, round(value * 100))
    minutes, rest = divmod(centis, 6000)
    seconds, fraction = divmod(rest, 100)
    return f"{minutes:02d}:{seconds:02d}.{fraction:02d}"


def _duration(info: dict, video: dict) -> float:
    for value in (video.get("duration"), info.get("format", {}).get("duration")):
        try:
            result = float(value)
            if math.isfinite(result) and result > 0:
                return result
        except (TypeError, ValueError):
            pass
    raise ValueError("Não foi possível determinar a duração deste vídeo.")


def _preview_dimensions(video: dict, max_width=640, max_height=640) -> tuple[int, int]:
    width, height = int(video["width"]), int(video["height"])
    try:
        numerator, denominator = map(float, video.get("sample_aspect_ratio", "1:1").split(":"))
        if denominator > 0 and numerator > 0:
            width *= numerator / denominator
    except (ValueError, TypeError):
        pass
    rotation = float(video.get("tags", {}).get("rotate", 0))
    for item in video.get("side_data_list", []):
        rotation = float(item.get("rotation", rotation))
    if round(rotation) % 180:
        width, height = height, width
    factor = min(max_width / width, max_height / height)
    return max(2, round(width * factor / 2) * 2), max(2, round(height * factor / 2) * 2)


_COLOR_ENGINE = None


def _color_filter(encoder: Path, video: dict, name: str) -> str:
    global _COLOR_ENGINE
    if _COLOR_ENGINE is None:
        sibling = Path(__file__).resolve().with_name("editar_reels.py")
        if sibling.is_file():
            module_name = "_reels_preview_color_engine"
            spec = importlib.util.spec_from_file_location(module_name, sibling)
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            spec.loader.exec_module(module)
            _COLOR_ENGINE = module
    if _COLOR_ENGINE is not None and hasattr(_COLOR_ENGINE, "color_conversion"):
        return _COLOR_ENGINE.color_conversion(str(encoder), video, name)
    if video.get("color_transfer") in {"arib-std-b67", "smpte2084"}:
        return ("zscale=t=linear:npl=100,format=gbrpf32le,"
                "zscale=p=bt709,tonemap=hable:desat=0,"
                "zscale=t=bt709:m=bt709:r=limited,format=yuv420p")
    return "format=yuv420p"


def _quiet_run(command, timeout=60) -> bytes:
    options = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    return subprocess.run([str(item) for item in command], stdin=subprocess.DEVNULL, capture_output=True,
                          check=True, timeout=timeout, **options).stdout


def media_info(path: Path, tools: Path) -> tuple[float, dict]:
    """Duração em segundos e dados do primeiro fluxo de vídeo."""
    info = json.loads(_quiet_run([tools / "ffprobe.exe", "-v", "error", "-show_streams", "-show_format",
                                  "-of", "json", path], 30))
    video = next((item for item in info.get("streams", []) if item.get("codec_type") == "video"
                  and not item.get("disposition", {}).get("attached_pic")), None)
    if video is None:
        raise ValueError("Este arquivo não tem imagem de vídeo.")
    return _duration(info, video), video


def video_frame(path: Path, tools: Path, seconds: float, video: dict, max_side: int | None = None):
    """Um quadro como imagem PIL; sem max_side sai na resolução original."""
    import io
    from PIL import Image

    filters = _color_filter(tools / "ffmpeg.exe", video, Path(path).name) + ",format=rgb24"
    if max_side:
        filters += f",scale={max_side}:{max_side}:force_original_aspect_ratio=decrease"
    data = _quiet_run([tools / "ffmpeg.exe", "-hide_banner", "-loglevel", "error", "-nostdin",
                       "-ss", f"{max(0.0, seconds):.3f}", "-i", path, "-map", "0:v:0", "-frames:v", "1",
                       "-vf", filters, "-threads", "2", "-f", "image2pipe", "-c:v", "png", "-"])
    if not data:
        raise ValueError("Não consegui pegar esse momento do vídeo.")
    image = Image.open(io.BytesIO(data))
    image.load()
    return image.convert("RGB")


def save_cover(video_path: Path, tools: Path, seconds: float, kind: str = "jpg", quality: int = 95,
               edge: int | None = None) -> Path:
    """Salva o quadro escolhido ao lado do vídeo, sem substituir nenhum arquivo. ``edge``: lado menor, para diminuir."""
    import io

    video_path = Path(video_path)
    _, video = media_info(video_path, tools)
    data = io.BytesIO()
    frame = video_frame(video_path, tools, seconds, video)
    if edge and min(frame.size) > edge:
        from PIL import Image

        factor = edge / min(frame.size)
        frame = frame.resize((round(frame.width * factor), round(frame.height * factor)), Image.LANCZOS)
    if kind == "png":
        frame.save(data, "PNG")
    else:
        frame.save(data, "JPEG", quality=quality, subsampling=0 if quality >= 90 else 2)
    number = 1
    while True:
        suffix = "" if number == 1 else f" ({number})"
        target = video_path.with_name(f"{video_path.stem}_capa{suffix}.{kind}")
        try:
            with target.open("xb") as output:
                output.write(data.getvalue())
            return target
        except FileExistsError:
            number += 1


class _WaveAudio:
    """WinMM waveaudio permite play/seek em milissegundos sem copiar o WAV."""

    def __init__(self, path: Path):
        if os.name != "nt":
            raise RuntimeError("O áudio da prévia requer Windows.")
        self.alias = "reels_" + uuid4().hex
        self.library = ctypes.WinDLL("winmm")
        self.library.mciSendStringW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p,
                                               ctypes.c_uint, ctypes.c_void_p]
        self.library.mciSendStringW.restype = ctypes.c_uint
        self.library.mciGetErrorStringW.argtypes = [ctypes.c_uint, ctypes.c_wchar_p, ctypes.c_uint]
        self.library.mciGetErrorStringW.restype = ctypes.c_int
        self.opened = False
        self._send(f'open "{path}" type waveaudio alias {self.alias}')
        self.opened = True
        try:
            self._send(f"set {self.alias} time format milliseconds")
        except Exception:
            self.close()
            raise

    def _send(self, command: str) -> str:
        answer = ctypes.create_unicode_buffer(256)
        code = self.library.mciSendStringW(command, answer, len(answer), None)
        if code:
            explanation = ctypes.create_unicode_buffer(256)
            self.library.mciGetErrorStringW(code, explanation, len(explanation))
            raise RuntimeError(explanation.value or f"Áudio do Windows indisponível ({code}).")
        return answer.value

    def play(self, start: float, end: float):
        self._send(f"play {self.alias} from {max(0, round(start * 1000))} to {max(1, round(end * 1000))}")

    def position(self) -> float:
        return float(self._send(f"status {self.alias} position")) / 1000

    def stop(self):
        if self.opened:
            with contextlib.suppress(Exception):
                self._send(f"stop {self.alias}")

    def close(self):
        if self.opened:
            self.stop()
            with contextlib.suppress(Exception):
                self._send(f"close {self.alias}")
            self.opened = False


@dataclass
class _Media:
    duration: float
    width: int
    height: int
    has_audio: bool
    color: str


class _Frames:
    def __init__(self, owner, position: float, generation: int):
        self.owner, self.position, self.generation = owner, position, generation
        self.frames = Queue(maxsize=6)
        self.stopped = Event()
        self.process = None
        self.ended = False
        self.thread = owner._thread(self._read)

    def stop(self):
        self.stopped.set()
        if self.process is not None:
            with contextlib.suppress(OSError):
                self.process.kill()

    def _read(self):
        process = None
        try:
            media = self.owner.media
            filters = (f"setpts=PTS-STARTPTS,fps={PREVIEW_FPS}:start_time=0,"
                       f"scale={media.width}:{media.height}:force_original_aspect_ratio=decrease,"
                       f"pad={media.width}:{media.height}:(ow-iw)/2:(oh-ih)/2,setsar=1,"
                       f"{media.color},format=rgb24")
            process = self.owner._spawn([
                str(self.owner.encoder), "-hide_banner", "-loglevel", "error", "-nostdin",
                "-ss", f"{self.position:.6f}", "-i", str(self.owner.path),
                "-map", "0:v:0", "-an", "-sn", "-dn", "-vf", filters,
                "-threads", "2", "-filter_threads", "2", "-pix_fmt", "rgb24", "-f", "rawvideo", "-",
            ], stderr=subprocess.DEVNULL)
            self.process = process
            if self.stopped.is_set():
                process.kill()
            frame_size = media.width * media.height * 3
            index = 0
            while not self.stopped.is_set() and not self.owner.closed.is_set():
                data = bytearray()
                while len(data) < frame_size:
                    chunk = process.stdout.read(frame_size - len(data))
                    if not chunk:
                        break
                    data.extend(chunk)
                if len(data) != frame_size:
                    break
                frame = (self.position + index / PREVIEW_FPS, bytes(data))
                while not self.stopped.is_set() and not self.owner.closed.is_set():
                    try:
                        self.frames.put(frame, timeout=0.1)
                        break
                    except Full:
                        pass
                index += 1
            if not self.stopped.is_set() and not self.owner.closed.is_set():
                code = process.wait(timeout=5)
                if code:
                    raise RuntimeError("Não foi possível decodificar este vídeo para a prévia.")
        except Exception as exc:
            if not self.stopped.is_set() and not self.owner.closed.is_set():
                self.owner.events.put(("video_error", (self.generation, str(exc))))
        finally:
            self.ended = True
            if process is not None:
                if process.poll() is None:
                    with contextlib.suppress(OSError):
                        process.kill()
                with contextlib.suppress(Exception):
                    process.wait(timeout=3)
                with contextlib.suppress(Exception):
                    process.stdout.close()
                self.owner._forget(process)


class _Preview:
    def __init__(self, parent, path: Path, encoder: Path, inspector: Path,
                 start: float, end: float | None, on_trim):
        self.path, self.encoder, self.inspector = Path(path), Path(encoder), Path(inspector)
        self.on_trim, self.initial_start, self.initial_end = on_trim, float(start), end
        self.closed = Event()
        self.process_lock, self.processes = Lock(), set()
        self.threads, self.events = [], Queue()
        self.media = None
        self.audio = None
        self.audio_ready = False
        self.audio_active = False
        self.playing = False
        self.pending_play = False
        self.stream = None
        self.pending_frame = None
        self.have_frame = False
        self.photo = None
        self.generation = 0
        self.position = self.trim_start = 0.0
        self.trim_end = 0.0
        self.clock_start = self.play_from = 0.0
        self.setting_slider = False
        self.seek_after = None
        self.resume_after_seek = False
        self.dragging = False
        base = Path(__file__).resolve().parent / "Temp"
        self.temporary = tempfile.TemporaryDirectory(prefix="previa_", dir=base if base.is_dir() else None)
        self.folder = Path(self.temporary.name)

        self.window = reels_sheet.Sheet(parent)
        theme.window(self.window, "Prévia — " + self.path.name)
        self.window.resizable(False, False)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.window.bind("<Destroy>", self._destroyed, add="+")
        px = lambda value: theme.px(self.window, value)
        reserved = 330 if on_trim is not None else 250
        self.bounds = (min(px(640), max(240, self.window.winfo_screenwidth() - px(120))),
                       min(px(640), max(200, self.window.winfo_screenheight() - px(reserved))))
        panel = tk.Frame(self.window, background=theme.BG)
        panel.pack(fill="both", expand=True, padx=px(14), pady=px(12))
        screen = tk.Frame(panel, background="black")
        screen.pack(fill="x")
        side = min(px(400), self.bounds[1])
        self.canvas = tk.Canvas(screen, width=side, height=side, background="black", highlightthickness=0)
        self.canvas.pack()
        self.image_item = self.canvas.create_image(0, 0, anchor="nw")
        self.slider = ttk.Scale(panel, from_=0, to=1, command=self._slide, state="disabled", takefocus=True,
                                style="Horizontal.TScale")
        self.slider.pack(fill="x", pady=(px(10), px(6)))
        self.slider.bind("<ButtonPress-1>", self._drag_start)
        self.slider.bind("<ButtonRelease-1>", self._drag_end)
        theme.seek_bar(self.slider)
        self.slider.bind("<Left>", lambda event: self._key_seek(-3))
        self.slider.bind("<Right>", lambda event: self._key_seek(3))
        controls = tk.Frame(panel, background=theme.BG)
        controls.pack(fill="x")
        self.play_button = ttk.Button(controls, text="Reproduzir", command=self.toggle, state="disabled",
                                      style="Bg.TButton" if on_trim is not None else "Primary.TButton")
        self.play_button.pack(side="left")
        self.sound = tk.BooleanVar(master=self.window, value=True)
        self.sound_button = ttk.Checkbutton(controls, text="Som", variable=self.sound, command=self._sound_changed,
                                            style="Bg.TCheckbutton")
        self.sound_button.pack(side="left", padx=px(14))
        self.time_label = tk.StringVar(master=self.window, value="00:00.00")
        tk.Label(controls, textvariable=self.time_label, fg=theme.TEXT, bg=theme.BG,
                 font=theme.BODY).pack(side="right")
        self.range_label = tk.StringVar(master=self.window)
        if on_trim is not None:
            trims = tk.Frame(panel, background=theme.BG)
            trims.pack(fill="x", pady=(px(10), 0))
            ttk.Button(trims, text="Marcar início", command=self.mark_start, style="Bg.TButton").pack(side="left")
            ttk.Button(trims, text="Marcar fim", command=self.mark_end, style="Bg.TButton").pack(
                side="left", padx=(px(6), 0))
            ttk.Button(trims, text="Vídeo inteiro", command=self.use_entire_video, style="Bg.TButton").pack(
                side="left", padx=(px(6), 0))
            self.apply_button = ttk.Button(trims, text="Usar trecho", command=self.apply, state="disabled",
                                           style="Primary.TButton")
            self.apply_button.pack(side="right", padx=(px(12), 0))
            tk.Label(panel, textvariable=self.range_label, fg=theme.TEXT, bg=theme.BG,
                     font=theme.BOLD).pack(pady=(px(8), 0))
        self.status = tk.StringVar(master=self.window, value="Abrindo vídeo…")
        theme.autowrap(tk.Label(panel, textvariable=self.status, fg=theme.MUTED, bg=theme.BG, font=theme.BODY,
                                width=1)).pack(fill="x", pady=(px(6), 0))
        self.window.bind("<space>", lambda event: (self.toggle(), "break")[1])
        self.window.bind("<Escape>", lambda event: self.close())
        self.window.bind("<Left>", lambda event: self._key_seek(-3))
        self.window.bind("<Right>", lambda event: self._key_seek(3))
        if on_trim is not None:
            self.window.bind("i", lambda event: self.mark_start())
            self.window.bind("o", lambda event: self.mark_end())
        self.window._reels_preview = self
        self.window.after_idle(self.window.focus_set)
        self._thread(self._load)
        self.tick_after = self.window.after(20, self._tick)

    def _thread(self, target):
        thread = Thread(target=target, daemon=True)
        self.threads.append(thread)
        thread.start()
        return thread

    def _spawn(self, command, *, stderr=subprocess.PIPE):
        options = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        with self.process_lock:
            if self.closed.is_set():
                raise RuntimeError("Prévia encerrada.")
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                       stderr=stderr, **options)
            self.processes.add(process)
        return process

    def _forget(self, process):
        with self.process_lock:
            self.processes.discard(process)

    def _run(self, command, timeout):
        process = self._spawn(command)
        try:
            output, error = process.communicate(timeout=timeout)
            if process.returncode:
                raise RuntimeError(error.decode("utf-8", errors="replace")[-1500:])
            return output
        finally:
            if process.poll() is None:
                with contextlib.suppress(OSError):
                    process.kill()
                with contextlib.suppress(Exception):
                    process.communicate(timeout=3)
            self._forget(process)

    def _load(self):
        try:
            info = json.loads(self._run([str(self.inspector), "-v", "error", "-show_streams",
                                        "-show_format", "-of", "json", str(self.path)], 30))
            video = next(item for item in info["streams"] if item.get("codec_type") == "video"
                         and not item.get("disposition", {}).get("attached_pic"))
            self.video = video
            width, height = _preview_dimensions(video, *self.bounds)
            media = _Media(_duration(info, video), width, height,
                           any(item.get("codec_type") == "audio" for item in info["streams"]),
                           _color_filter(self.encoder, video, self.path.name))
            if self.closed.is_set():
                return
            self.events.put(("loaded", media))
        except Exception as exc:
            self.events.put(("fatal", str(exc)))
            return
        if not media.has_audio:
            return
        try:
            audio = self.folder / "audio.wav"
            self._run([str(self.encoder), "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                       "-i", str(self.path), "-map", "0:a:0", "-vn", "-sn", "-dn",
                       "-af", "aresample=48000:async=1:first_pts=0,apad",
                       "-t", f"{media.duration:.6f}", "-ac", "2", "-ar", "48000",
                       "-c:a", "pcm_s16le", str(audio)], 300)
            self.events.put(("audio", audio))
        except Exception:
            self.events.put(("audio_error", None))

    def _loaded(self, media):
        self.media = media
        self.trim_start = min(max(0.0, self.initial_start), max(0.0, media.duration - 0.04))
        self.trim_end = min(media.duration, float(self.initial_end) if self.initial_end is not None else media.duration)
        if self.trim_end <= self.trim_start:
            self.trim_end = media.duration
        self.position = self.trim_start
        self.canvas.configure(width=media.width, height=media.height)
        self.slider.configure(to=media.duration, state="normal")
        self.play_button.configure(state="normal")
        if self.on_trim is not None:
            self.apply_button.configure(state="normal")
        self._keep_on_screen()
        self.audio_ready = not media.has_audio
        if not media.has_audio:
            self.sound_button.configure(state="disabled")
            self.sound.set(False)
        self.status.set("Preparando áudio…" if media.has_audio else "Vídeo sem áudio.")
        self._range_text()
        self._seek(self.position)

    def _keep_on_screen(self):
        """O vídeo aberto muda a altura da janela: recoloca para o rodapé não sair da tela."""
        if not hasattr(self.window, "wm_geometry") or isinstance(self.window, reels_sheet.Sheet):
            return  # na aba Cortar vídeo o reprodutor fica dentro da tela principal
        self.window.update_idletasks()
        x = min(self.window.winfo_x(), self.window.winfo_screenwidth() - self.window.winfo_reqwidth() - 16)
        y = min(self.window.winfo_y(), self.window.winfo_screenheight() - self.window.winfo_reqheight()
                - theme.px(self.window, 84))
        self.window.geometry(f"+{max(0, x)}+{max(0, y)}")

    def _range_text(self):
        self.range_label.set(f"Início {_seconds(self.trim_start)}   Fim {_seconds(self.trim_end)}"
                             f"   Trecho {_seconds(self.trim_end - self.trim_start)}")

    def _seek(self, position, resume=False):
        if self.media is None or self.closed.is_set():
            return
        self._pause()
        self.position = min(max(0.0, float(position)), self.media.duration)
        if self.stream is not None:
            self.stream.stop()
        self.generation += 1
        self.pending_frame, self.have_frame = None, False
        self.pending_play = resume
        origin = min(self.position, max(0.0, self.media.duration - 1 / PREVIEW_FPS))
        self.stream = _Frames(self, origin, self.generation)
        self._update_slider()

    def _update_slider(self):
        self.setting_slider = True
        self.slider.set(self.position)
        self.setting_slider = False
        total = self.media.duration if self.media else 0
        self.time_label.set(f"{_seconds(self.position)} / {_seconds(total)}")

    def _now(self):
        position = self.play_from + time.monotonic() - self.clock_start
        if self.audio_active and self.audio is not None:
            try:
                position = max(self.play_from, self.audio.position())
            except Exception:
                self.audio_active = False
                self.audio.stop()
                self.status.set("Áudio indisponível. A prévia continua sem som.")
        return min(max(0.0, position), self.media.duration)

    def _pause(self):
        if self.playing:
            self.position = self._now()
        self.playing = self.pending_play = False
        if self.audio is not None:
            self.audio.stop()
        self.audio_active = False
        self.play_button.configure(text="Reproduzir")

    def _play(self):
        if self.media is None:
            return
        if self.position < self.trim_start or self.position >= self.trim_end - 0.01:
            self._seek(self.trim_start, resume=True)
            return
        if not self.have_frame or (self.sound.get() and not self.audio_ready):
            self.pending_play = True
            self.status.set("Preparando áudio…" if not self.audio_ready else "Preparando vídeo…")
            return
        self.pending_play = False
        self.play_from, self.clock_start = self.position, time.monotonic()
        self.audio_active = False
        if self.sound.get() and self.audio is not None:
            try:
                self.audio.play(self.position, self.trim_end)
                self.audio_active = True
            except Exception:
                self.status.set("Áudio indisponível. A prévia continua sem som.")
        self.playing = True
        self.play_button.configure(text="Pausar")

    def toggle(self):
        if self.playing or self.pending_play:
            self._pause()
        else:
            self._play()

    def _sound_changed(self):
        resume = self.playing or self.pending_play
        self._pause()
        if resume:
            self._play()

    def _drag_start(self, event):
        self.dragging = True
        self.resume_after_seek = self.playing or self.pending_play
        self._pause()

    def _drag_end(self, event):
        self.dragging = False
        if self.seek_after is not None:
            self.window.after_cancel(self.seek_after)
            self.seek_after = None
        self._seek(float(self.slider.get()), resume=self.resume_after_seek)
        self.resume_after_seek = False

    def _slide(self, value):
        if self.setting_slider or self.media is None:
            return
        if self.playing:
            self.resume_after_seek = True
            self._pause()
        self.position = float(value)
        if self.seek_after is not None:
            self.window.after_cancel(self.seek_after)
        self.seek_after = self.window.after(150, self._slide_commit)

    def _slide_commit(self):
        self.seek_after = None
        self._seek(self.position, resume=self.resume_after_seek and not self.dragging)
        if not self.dragging:
            self.resume_after_seek = False

    def _key_seek(self, delta):
        self._seek(self.position + delta, resume=self.playing or self.pending_play)
        return "break"

    def mark_start(self):
        if self.media is None or self.on_trim is None:
            return
        self._pause()
        self.trim_start = min(self.position, max(0.0, self.media.duration - 0.04))
        if self.trim_end <= self.trim_start:
            self.trim_end = self.media.duration
        self._range_text()

    def mark_end(self):
        if self.media is None or self.on_trim is None:
            return
        self._pause()
        if self.position <= self.trim_start + 0.01:
            messagebox.showinfo("Fim do trecho", "Escolha um fim depois do início do trecho.", parent=self.window)
            return
        self.trim_end = min(self.position, self.media.duration)
        self._range_text()

    def apply(self):
        if self.media is None or self.on_trim is None:
            return
        try:
            self.on_trim(float(self.trim_start), float(self.trim_end))
        except Exception as exc:
            messagebox.showerror("Trecho", str(exc), parent=self.window)
            return
        self.close()

    def use_entire_video(self):
        if self.media is None or self.on_trim is None:
            return
        try:
            self.on_trim(0.0, None)
        except Exception as exc:
            messagebox.showerror("Trecho", str(exc), parent=self.window)
            return
        self.close()

    def _show(self, data):
        header = f"P6\n{self.media.width} {self.media.height}\n255\n".encode("ascii")
        self.photo = tk.PhotoImage(master=self.window, data=header + data, format="PPM")
        self.canvas.itemconfigure(self.image_item, image=self.photo)
        self.have_frame = True

    def _tick(self):
        if self.closed.is_set():
            return
        try:
            while True:
                kind, value = self.events.get_nowait()
                if kind == "loaded":
                    self._loaded(value)
                elif kind == "audio":
                    try:
                        self.audio = _WaveAudio(value)
                        self.status.set("Espaço: reproduzir ou pausar. Setas: avançar ou voltar.")
                    except Exception:
                        self.audio = None
                        self.status.set("Áudio indisponível. A prévia funciona sem som.")
                    self.audio_ready = True
                elif kind == "audio_error":
                    self.audio_ready = True
                    self.status.set("Áudio indisponível. A prévia funciona sem som.")
                elif kind == "fatal":
                    self.status.set("Não consegui abrir este vídeo: " + value)
                elif kind == "video_error" and value[0] == self.generation:
                    self._pause()
                    self.status.set(value[1])
        except Empty:
            pass
        if self.playing:
            self.position = self._now()
            if self.position >= self.trim_end - 0.001:
                self._pause()
                self.position = self.trim_end
            self._update_slider()
        if self.stream is not None:
            while True:
                if self.pending_frame is None:
                    try:
                        self.pending_frame = self.stream.frames.get_nowait()
                    except Empty:
                        break
                stamp, data = self.pending_frame
                if self.have_frame and stamp > self.position + 0.5 / PREVIEW_FPS:
                    break
                self.pending_frame = None
                self._show(data)
        if self.pending_play and self.have_frame and (self.audio_ready or not self.sound.get()):
            self._play()
        self.tick_after = self.window.after(20, self._tick)

    def close(self):
        if self.closed.is_set():
            return
        self.closed.set()
        with contextlib.suppress(tk.TclError):
            self.window.after_cancel(self.tick_after)
            if self.seek_after is not None:
                self.window.after_cancel(self.seek_after)
        if self.audio is not None:
            self.audio.close()
        if self.stream is not None:
            self.stream.stop()
        with self.process_lock:
            for process in self.processes:
                with contextlib.suppress(OSError):
                    process.kill()
        with contextlib.suppress(tk.TclError):
            self.window.destroy()

        def cleanup():
            deadline = time.monotonic() + 8
            for thread in self.threads:
                thread.join(timeout=max(0, deadline - time.monotonic()))
            for attempt in range(4):
                try:
                    self.temporary.cleanup()
                    break
                except OSError:
                    time.sleep(0.15)

        Thread(target=cleanup, daemon=False).start()

    def _destroyed(self, event):
        if event.widget is self.window:
            self.close()


def open_preview(parent, path: Path, encoder: Path, inspector: Path,
                 start: float = 0, end: float | None = None, on_trim=None):
    """Abre e devolve um Toplevel; on_trim recebe inicio/fim em segundos.

Som e vídeo são locais. Fechar cancela decodificadores e remove o WAV temporario.
    'Video inteiro' chama on_trim(0.0, None). Cancelar nunca chama o callback.
"""
    return _Preview(parent, Path(path), Path(encoder), Path(inspector), start, end, on_trim).window
