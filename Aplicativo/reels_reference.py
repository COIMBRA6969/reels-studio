"""Referências e roteiro por cena, com cópia do texto no Reels Studio."""

import json
import math
import os
from pathlib import Path
from queue import Empty, Queue
import re
import statistics
import subprocess
import tempfile
from threading import Event, Thread
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from urllib.parse import urlsplit
import webbrowser

import reels_sheet
import reels_theme as theme


KNOWN_REEL = "https://www.instagram.com/reel/DfxzrC2pvJE/"
KNOWN_TRACK = "Love — gamza"
INSTAGRAM_AUDIO = "https://www.instagram.com/reels/audio/1595301322251129/"
SPOTIFY_AUDIO = "https://open.spotify.com/track/007pNUgxUrSRiaiKgJ2iFd"
APPLE_MUSIC_RELEASE = "https://music.apple.com/us/album/love-ep/6827822528"
MAX_ANALYSIS_SECONDS = 120.0


def checked_link(text: str) -> str:
    link = text.strip()
    try:
        parsed = urlsplit(link)
        valid = (len(link) <= 4096 and not re.search(r"[\s\x00-\x1f]", link)
                 and parsed.scheme in {"http", "https"} and parsed.hostname
                 and parsed.username is None and parsed.password is None)
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("Cole um link que comece com https:// ou http://.")
    return link


def bind_reference_paste(entry, value: tk.StringVar, start, show_problem):
    """Replace the link field and start one job for an explicit clipboard paste."""
    def paste(_event=None):
        if str(entry.cget("state")) != "normal":
            return "break"
        try:
            clipboard = entry.clipboard_get().strip()
        except tk.TclError:
            clipboard = ""
        from reels_links import LinkReferenceError, link_from_paste
        try:
            link = link_from_paste(clipboard)
        except LinkReferenceError as error:
            show_problem(str(error))
            return "break"
        value.set(link)
        entry.icursor("end")
        start()
        return "break"

    entry.bind("<<Paste>>", paste)
    return paste


def known_music(text: str) -> bool:
    try:
        url = urlsplit(checked_link(text))
    except ValueError:
        return False
    return url.hostname in {"instagram.com", "www.instagram.com"} and url.path.rstrip("/") in {
        "/reel/DfxzrC2pvJE", "/reels/DfxzrC2pvJE",
    }


def chrome_reel_url(text: str) -> str | None:
    try:
        parsed = urlsplit(checked_link(text))
        if (parsed.scheme == "https" and parsed.port in (None, 443)
                and parsed.hostname in {"instagram.com", "www.instagram.com", "m.instagram.com"}):
            match = re.fullmatch(r"/reels?/([A-Za-z0-9_-]{3,128})/?", parsed.path)
            if match:
                return f"https://www.instagram.com/reel/{match.group(1)}/"
    except ValueError:
        pass
    return None


def browse_link(link: str, *, require_chrome: bool = False) -> None:
    for variable in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        root = os.environ.get(variable)
        if root:
            chrome = Path(root) / "Google" / "Chrome" / "Application" / "chrome.exe"
            if chrome.is_file():
                subprocess.Popen([str(chrome), link], stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return
    if require_chrome:
        raise OSError("Não encontrei o Chrome instalado. Escolha o vídeo salvo no computador.")
    if not webbrowser.open(link, new=2):
        raise OSError("O navegador não abriu o link.")


def clock_text(seconds: float) -> str:
    whole = int(max(0, seconds))
    return f"{whole // 60}:{whole % 60:02d}"


def _run(command, *, timeout=180):
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run([str(item) for item in command], check=True, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=timeout,
                          creationflags=flags, stdin=subprocess.DEVNULL, env=env)


def _probe(path: Path, tools: Path) -> dict:
    return json.loads(_run([tools / "ffprobe.exe", "-v", "error", "-protocol_whitelist", "file,pipe",
                            "-show_streams", "-show_format", "-of", "json", path], timeout=45).stdout)


def _video_info(data: dict) -> dict:
    video = next((v for v in data["streams"] if v.get("codec_type") == "video"
                  and not v.get("disposition", {}).get("attached_pic")), None)
    if not video:
        raise ValueError("O arquivo escolhido não contém um vídeo.")
    return video


def _normalization_filter(video: dict) -> str:
    # Bounded dimensions, complete image and square pixels; FFmpeg autorotate
    # applies the iPhone display matrix before the user filter graph.
    geometry = ("fps=fps=30:start_time=0,"
                "scale=w='if(gte(dar,1),640,max(2,trunc(640*dar/2)*2))':"
                "h='if(gte(dar,1),max(2,trunc(640/dar/2)*2),640)':flags=bilinear,setsar=1,")
    transfer = video.get("color_transfer")
    if transfer in {"smpte2084", "arib-std-b67"}:
        primary = "bt709" if video.get("color_primaries") == "bt709" else "bt2020"
        matrix = "bt709" if video.get("color_space") == "bt709" else "bt2020nc"
        color_range = "full" if video.get("color_range") in {"pc", "jpeg"} else "limited"
        color = (f"zscale=pin={primary}:tin={transfer}:min={matrix}:rin={color_range}:"
                 "p=bt709:t=linear:m=gbr:r=full:npl=100,format=gbrpf32le,tonemap=tonemap=hable:desat=0,"
                 "zscale=pin=bt709:tin=linear:min=gbr:rin=full:p=bt709:t=bt709:m=bt709:r=limited,")
    else:
        color = ""
    return geometry + color + ("format=yuv420p,setparams=range=limited:color_primaries=bt709:"
                               "color_trc=bt709:colorspace=bt709,sidedata=mode=delete,setpts=N/(30*TB)")


def _finite_number(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def _checked_result(data, limit: float) -> dict:
    if not isinstance(data, dict) or data.get("method") != "adaptive":
        raise ValueError("Resposta inesperada do detector de cenas.")
    end = data.get("analyzed_seconds")
    if not _finite_number(end) or not 0 < end <= limit + 0.04:
        raise ValueError("Duracao inesperada na analise de cenas.")
    end = min(float(end), limit)
    cuts = data.get("cuts")
    if not isinstance(cuts, list) or len(cuts) > 4000:
        raise ValueError("Lista de cortes invalida.")
    if any(not _finite_number(value) or not 0 < value < end for value in cuts):
        raise ValueError("Tempo de corte invalido.")
    if any(left >= right for left, right in zip(cuts, cuts[1:])):
        raise ValueError("Os cortes devem estar em ordem e sem repeticao.")
    return {"method": "adaptive", "analyzed_seconds": end, "cuts": [float(value) for value in cuts]}


def _basic_scenes(path: Path, tools: Path, duration: float) -> dict:
    detected = _run([
        tools / "ffmpeg.exe", "-hide_banner", "-nostdin", "-loglevel", "info",
        "-protocol_whitelist", "file,pipe", "-t", f"{duration:.6f}", "-i", path,
        "-map", "0:V:0", "-an", "-sn", "-dn", "-filter_threads", "2",
        "-vf", r"fps=8,select=gt(scene\,0.30),showinfo", "-f", "null", "-",
    ])
    hits = sorted({float(raw) for raw in re.findall(r"pts_time:([0-9]+(?:\.[0-9]+)?)", detected.stderr)})
    cuts = []
    for hit in hits:
        if 0.1 < hit < duration - 0.1 and (not cuts or hit - cuts[-1] >= 0.2):
            cuts.append(round(hit, 6))
    return {"method": "basic", "analyzed_seconds": duration, "cuts": cuts}


def _time_text(seconds: float) -> str:
    tenths = max(0, int(math.floor(seconds * 10 + 0.5)))
    minutes, rest = divmod(tenths, 600)
    whole, fraction = divmod(rest, 10)
    return f"{minutes}:{whole:02d},{fraction}"


def _duration_text(seconds: float) -> str:
    return f"{seconds:.1f}".replace(".", ",") + " s"


def recording_guide(result: dict, total: float, width: int, height: int) -> str:
    end = result["analyzed_seconds"]
    cuts = result["cuts"]
    boundaries = [0.0, *cuts, end]
    scenes = list(zip(boundaries, boundaries[1:]))
    lengths = [stop - start for start, stop in scenes]
    typical = statistics.median(lengths)
    guide = [f"Referência: {_time_text(total)} • {'vertical' if height > width else 'horizontal ou quadrada'}", ""]
    if result["method"] == "basic":
        guide.extend(["ESTIMATIVA BÁSICA: o detector avançado não ficou disponível. Os tempos abaixo foram "
                      "estimados por mudanças fortes de imagem e podem confundir movimento com corte.", ""])
    else:
        guide.extend(["Mudanças de plano detectadas automaticamente. Confira cada marca assistindo à referência.", ""])
    if total > end + 0.05:
        guide.extend([f"Analisei somente {_time_text(0)} a {_time_text(end)}. O arquivo tem {_time_text(total)}; "
                      "o restante não foi analisado. O limite é de 2 minutos por referência.", ""])
    else:
        guide.extend([f"A análise cobre o vídeo inteiro: {_time_text(0)} a {_time_text(end)}.", ""])
    guide.append(f"Ritmo da amostra: {len(scenes)} plano(s). Duração típica: {_duration_text(typical)}.")
    if not cuts:
        guide.append("Não apareceu uma troca clara de plano; pode ser uma tomada contínua ou ter transições suaves.")
    guide.extend(["", "TEMPOS PARA REVER", "Cada plano é um trecho de imagem entre duas mudanças."])
    for index, (start, stop) in enumerate(scenes, start=1):
        guide.append(f"Plano {index}: {_time_text(start)} → {_time_text(stop)}  ({_duration_text(stop - start)})")
    guide.extend([
        "", "COMO GRAVAR COM ESSE RITMO",
        "1. Apoie o celular na vertical, limpe a lente e deixe a luz vir de frente. "
        "Antes de gravar, combine com a pessoa uma ação simples para mostrar.",
        "2. Use a lista de tempos para rever o que a pessoa faz e decidir o que gravar. "
        "Observe a distância da câmera, a posição da pessoa, o gesto e o detalhe mostrado.",
        f"3. A duração típica da amostra é {_duration_text(typical)}. Para um plano com essa duração, "
        f"grave pelo menos {_duration_text(typical + 2)}: deixe cerca de 1 segundo antes e depois da ação. "
        "Depois ajuste o início e o fim no botão ‘Ver e cortar’.",
        "4. Se houver várias trocas, varie o enquadramento: uma visão mais aberta, uma mais próxima "
        "e um detalhe, conforme fizer sentido. Para uma passagem contínua, termine uma parte "
        "na posição ou no gesto em que a próxima vai começar.",
        "5. Você pode gravar tudo em um arquivo ou usar quantas partes precisar. "
        "Adicione as partes no app, confira a ordem e ajuste os cortes antes de editar.",
        "", "Os tempos são aproximados. Movimentos rápidos, flashes e transições suaves podem mudar "
        "a detecção. Use a lista como guia de ritmo e confirme as passagens na prévia.",
    ])
    return "\n".join(guide)


def reference_timeline(path: Path, tools: Path, *, scenes_python: Path | None = None,
                       temporary_root: Path | None = None, limit_seconds: float = MAX_ANALYSIS_SECONDS,
                       report=None) -> tuple[dict, float, int, int]:
    """Return local scene timing and displayed geometry; leave no sample files.

    ``result`` contains method, analyzed_seconds, cuts, and scenes as dictionaries
    with start/end seconds. Timings use the source's FFmpeg/container origin.
    """
    if report is not None:
        report("Preparando o vídeo para localizar as cenas…")
    if str(path).startswith("\\\\"):
        raise ValueError("Escolha uma referência salva neste computador.")
    path = path.resolve(strict=True)
    if not path.is_file() or str(path).startswith("\\\\"):
        raise ValueError("Escolha um arquivo de vídeo local.")
    if not _finite_number(limit_seconds) or not 0 < limit_seconds <= MAX_ANALYSIS_SECONDS:
        raise ValueError("O limite de análise deve estar entre 0 e 120 segundos.")
    data = _probe(path, tools)
    video = _video_info(data)
    duration = float(data.get("format", {}).get("duration", 0))
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("Não consegui ler a duração da referência.")
    limit = min(duration, float(limit_seconds))
    root = tools.parent.parent
    python = scenes_python or root / "Ferramentas" / "plugins" / "scenes" / "Scripts" / "python.exe"
    scratch = temporary_root or root / "Temp"
    scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="referencia_", dir=scratch) as folder:
        normalized = Path(folder) / "amostra.mp4"
        _run([tools / "ffmpeg.exe", "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
              "-protocol_whitelist", "file,pipe", "-t", f"{limit:.6f}", "-i", path,
              "-map", "0:V:0", "-an", "-sn", "-dn", "-filter_threads", "2",
              "-vf", _normalization_filter(video), "-c:v", "libx264", "-preset", "ultrafast", "-crf", "20",
              "-threads", "2", "-pix_fmt", "yuv420p", "-colorspace", "bt709", "-color_primaries", "bt709",
              "-color_trc", "bt709", "-color_range", "tv", "-map_metadata", "-1",
              "-metadata:s:v:0", "rotate=0", "-movflags", "+faststart", normalized])
        prepared = _probe(normalized, tools)
        geometry = _video_info(prepared)
        analyzed = min(limit, float(prepared["format"]["duration"]))
        try:
            worker = Path(__file__).with_name("reels_scenes.py")
            if not python.is_file() or not worker.is_file():
                raise FileNotFoundError("Detector avançado não instalado.")
            if report is not None:
                report("Localizando as mudanças de cena…")
            raw = _run([python, worker, normalized, f"{analyzed:.6f}"], timeout=120)
            result = _checked_result(json.loads(raw.stdout), analyzed)
        except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
            if report is not None:
                report("Estimando as mudanças de imagem…")
            result = _basic_scenes(normalized, tools, analyzed)
        boundaries = [0.0, *result["cuts"], result["analyzed_seconds"]]
        result["scenes"] = [{"start": float(start), "end": float(end)}
                            for start, end in zip(boundaries, boundaries[1:])]
        if report is not None:
            report(f"Encontrei {len(result['scenes'])} cena(s) na amostra.")
        return result, duration, int(geometry["width"]), int(geometry["height"])


def analyze_local(path: Path, tools: Path, *, scenes_python: Path | None = None,
                  temporary_root: Path | None = None, limit_seconds: float = MAX_ANALYSIS_SECONDS) -> str:
    """Compatibility wrapper for the basic rhythm/recording guide."""
    result, duration, width, height = reference_timeline(
        path, tools, scenes_python=scenes_python, temporary_root=temporary_root, limit_seconds=limit_seconds)
    return recording_guide(result, duration, width, height)


def build_editing_profile(path: Path, root: Path, report=None) -> dict:
    """Measure shot timing and suggest framing for a vertical export."""
    from reels_photos import PHOTO_SUFFIXES, read_photo

    if path.suffix.casefold() in PHOTO_SUFFIXES:
        with read_photo(path, max_edge=640) as photo:
            width, height = photo.size
        if report is not None:
            report("Enquadramento da foto analisado.")
        return {"scene_seconds": [], "framing": "cover" if height >= 1.55 * width else "fit"}
    original = path.stat()
    result, duration, width, height = reference_timeline(path, root / "Ferramentas" / "ffmpeg", report=report)
    final = path.stat()
    if (original.st_size, original.st_mtime_ns) != (final.st_size, final.st_mtime_ns):
        raise ValueError("A referência mudou durante a análise. Aguarde a cópia terminar e tente novamente.")

    end = result["analyzed_seconds"]
    complete = duration <= MAX_ANALYSIS_SECONDS
    durations = []
    if result["cuts"]:
        previous = 0.0
        # Very short detections often come from flashes around a real transition.
        for boundary in [*result["cuts"], *([end] if complete else [])]:
            if boundary - previous >= 0.25:
                durations.append(round(boundary - previous, 3))
                previous = boundary
            if len(durations) == 48:
                break

    framing = "cover" if height >= 1.55 * width else "fit"
    if report is not None:
        rhythm = (f"planos de cerca de {_duration_text(statistics.median(durations))}"
                  if durations else "ritmo contínuo")
        report(f"Referência analisada: {rhythm}.")
    return {"scene_seconds": durations, "framing": framing, "reference_seconds": round(end, 3)}


def open_reference(parent: tk.Misc, root: Path, preview, *, use_sound=None, separate_sound=None,
                   initial_link=None, initial_video=None, use_for_edit=None) -> tk.Toplevel:
    """Open the script panel; supplied initial input starts after the UI is ready."""
    panel = reels_sheet.Sheet(parent)
    panel.reference_running = False
    theme.window(panel, "Roteiro de gravação")
    px = lambda value: theme.px(panel, value)
    screen_width, screen_height = panel.winfo_screenwidth(), panel.winfo_screenheight()
    width = min(px(780), screen_width - 48)
    height = min(px(680), screen_height - px(40) - 56)
    panel.geometry(f"{width}x{height}+{max(0, (screen_width - width) // 2)}+{max(0, (screen_height - height - 70) // 2)}")
    low = (min(px(600), width), min(px(500), height))
    panel.minsize(*low)
    panel.resizable(True, True)
    page = theme.ScrollPage(panel)
    page.pack(fill="both", expand=True)
    main = ttk.Frame(page.inner, padding=px(18))
    main.pack(fill="both", expand=True)
    main.grid_columnconfigure(0, weight=1)
    main.grid_rowconfigure(2, weight=1, minsize=px(110))
    config = root / "referencia_reels.txt"
    if initial_link is not None:
        initial = str(initial_link)
    elif initial_video is not None:
        initial = ""
    else:
        try:
            initial = config.read_text(encoding="utf-8").strip()
        except OSError:
            initial = KNOWN_REEL
    link = tk.StringVar(master=panel, value=initial)
    status = tk.StringVar(master=panel, value="Cole o link para começar o download, ou escolha um vídeo salvo.")
    source_text = tk.StringVar(master=panel, value="Referência ainda não selecionada")
    chosen: Path | None = None
    edit_source: Path | str | None = None
    script_text = ""
    pending = False
    closed = False
    poll_id = None
    kickoff_id = None
    fit_id = None
    events = Queue()
    sound = stems = None
    browser_link = None
    browser_watch: Event | None = None

    def show_text(text: str) -> None:
        notes.configure(state="normal")
        notes.delete("1.0", "end")
        notes.insert("1.0", text)
        notes.configure(state="disabled")
        notes.yview_moveto(0)

    def fit_controls() -> None:
        nonlocal fit_id
        fit_id = None
        if not closed:
            page.refresh()
            needed = main.winfo_reqwidth() + px(14)
            panel.minsize(max(low[0], min(needed, screen_width - 48)), low[1])
            tall = min(main.winfo_reqheight() + px(28), screen_height - px(40) - 56)
            if extras_open and panel.state() == "normal" and panel.winfo_height() < tall:
                top = max(0, min(panel.winfo_y(), screen_height - tall - px(40) - 40))
                panel.geometry(f"{max(panel.winfo_width(), min(needed, screen_width - 48))}x{tall}+{panel.winfo_x()}+{top}")

    def fit_after_layout() -> None:
        nonlocal fit_id
        if fit_id is not None:
            panel.after_cancel(fit_id)
        fit_id = panel.after_idle(fit_controls)

    def refresh_controls() -> None:
        state = "disabled" if pending else "normal"
        generate.configure(state=state)
        pick.configure(state=state)
        paste_button.configure(state=state)
        link_entry.configure(state=state)
        copy.configure(state="normal" if script_text and not pending else "disabled")
        if apply_reference is not None:
            apply_reference.configure(state="normal" if script_text and not pending and edit_source is not None
                                      else "disabled")
        available = chosen is not None and chosen.is_file()
        play.configure(state="normal" if available else "disabled")
        paint_generate()
        for button in (sound, stems):
            if button is not None:
                button.configure(state="normal" if available and not pending else "disabled")
        if browser_link is not None and not pending:
            browser_download.configure(text="Parar de acompanhar" if browser_watch is not None
                                       else "Abrir no Chrome para baixar")
            browser_download.grid()
        else:
            browser_download.grid_remove()
        fit_after_layout()

    def stop_watching() -> None:
        nonlocal browser_watch
        if browser_watch is not None:
            browser_watch.set()
            browser_watch = None

    def report(text: str) -> None:
        if not closed:
            events.put(("progress", str(text)))

    def begin(*, video=None, url=None) -> bool:
        nonlocal chosen, pending, script_text, browser_link, edit_source
        if pending:
            panel.bell()
            return False
        stop_watching()
        browser_link = None
        try:
            if video is not None:
                if str(video).startswith("\\\\"):
                    raise ValueError("Escolha um vídeo salvo neste computador.")
                selected = Path(video).resolve(strict=True)
                if not selected.is_file():
                    raise ValueError("O vídeo selecionado não está disponível. Escolha o arquivo novamente.")
                correct_link = None
            else:
                selected = None
                from reels_links import LinkReferenceError, link_from_paste
                try:
                    correct_link = link_from_paste(str(url if url is not None else link.get()))
                except LinkReferenceError as exc:
                    raise ValueError(str(exc)) from None
        except (OSError, ValueError) as exc:
            script_text = ""
            status.set("Confira a referência antes de gerar o roteiro.")
            show_text(str(exc))
            refresh_controls()
            return False
        chosen = selected
        edit_source = selected if selected is not None else correct_link
        script_text = ""
        pending = True
        panel.reference_running = True
        source_text.set(f"Vídeo salvo: {selected.name}" if selected is not None else "Referência: link público")
        status.set("Baixando o vídeo de referência…" if correct_link is not None
                   else "Gerando o roteiro. O modelo local pode levar alguns minutos.")
        show_text("O roteiro por cena aparecerá aqui. Você pode continuar usando o aplicativo enquanto aguarda.")
        progress.grid()
        progress.start(40)
        refresh_controls()

        def work() -> None:
            phase = "tools"
            try:
                # Lazy imports keep the timeline usable by the script builder
                # without a circular import or loading the model in Tk's thread.
                from reels_roteiro import build_recording_script
                if correct_link is not None:
                    phase = "link"
                    from reels_links import prepare_saved_reference
                    report("Acessando o link público da referência…")
                    # Shared with the editor: a Reel saved once is never downloaded again.
                    downloaded = prepare_saved_reference(root, correct_link, report)
                    phase = "script"
                    text = build_recording_script(downloaded, root, report)
                else:
                    phase = "script"
                    report("Abrindo o vídeo salvo para montar o roteiro…")
                    text = build_recording_script(selected, root, report)
                if not isinstance(text, str) or not text.strip():
                    raise ValueError("O modelo não retornou um roteiro legível. Tente novamente.")
                if not closed:
                    events.put(("done", text.strip()))
            except Exception as exc:
                detail = " ".join(str(exc).split())[:1400]
                fallback = None
                if isinstance(exc, ImportError):
                    headline = "As ferramentas de roteiro ainda não estão disponíveis."
                    message = "Conclua a instalação das ferramentas locais e tente novamente.\n\n" + detail
                elif phase == "link":
                    headline = "Não consegui acessar esse link."
                    fallback = chrome_reel_url(correct_link)
                    if fallback:
                        message = ("O download sem login ficou indisponível para este Reel. "
                                   "Você pode gerar o roteiro com um arquivo em ‘Analisar vídeo salvo’. "
                                   "Em ‘Áudio e opções do link’ fica o acompanhamento opcional do Chrome.")
                    else:
                        message = (detail + "\n\nSe você já tem o arquivo, clique em ‘Analisar vídeo salvo’ "
                                   "para gerar o roteiro.")
                else:
                    headline = "Não consegui gerar o roteiro deste vídeo."
                    message = detail or "Confira se o vídeo ainda existe e tente selecionar o arquivo novamente."
                if not closed:
                    events.put(("error", (headline, message, fallback)))
        try:
            Thread(target=work, daemon=True).start()
        except RuntimeError:
            pending = False
            panel.reference_running = False
            try:
                progress.stop()
                progress.grid_remove()
            except tk.TclError:
                pass
            status.set("Não consegui iniciar o roteiro agora. Tente novamente.")
            refresh_controls()
            return False
        return True

    def watch_chrome() -> None:
        nonlocal browser_watch
        if browser_watch is not None:
            stop_watching()
            status.set("Acompanhamento encerrado. Você pode escolher um vídeo salvo.")
            refresh_controls()
            return
        if pending or browser_link is None:
            return
        try:
            from reels_chrome_download import ChromeDownload
            tracker = ChromeDownload(browser_link, started_at=time.time(), user_initiated=True)
            browse_link(browser_link, require_chrome=True)
        except (ImportError, OSError, ValueError) as exc:
            status.set("Escolha o vídeo salvo no computador para continuar.")
            show_text(str(exc))
            return

        active = Event()
        browser_watch = active
        status.set("Aguardando o download no Chrome…")
        show_text("Se houver a opção Baixar no Instagram, use-a no Chrome. "
                  "O app vai procurar por até dois minutos um download concluído desse Reel. "
                  "Você também pode selecionar o arquivo em ‘Analisar vídeo salvo’.")
        refresh_controls()

        def monitor() -> None:
            try:
                path = tracker.wait(timeout=120, cancellation_event=active)
            except (OSError, ValueError):
                path = None
            if not active.is_set():
                events.put(("browser_download", (active, path)))

        try:
            Thread(target=monitor, daemon=True).start()
        except RuntimeError:
            stop_watching()
            status.set("Escolha o vídeo salvo no computador para continuar.")
            refresh_controls()

    def use_reference(initial_link=None, initial_video=None) -> bool:
        if closed or pending:
            if not closed:
                panel.deiconify()
                panel.lift()
            return False
        if initial_video is not None:
            return begin(video=initial_video)
        if initial_link is not None:
            link.set(str(initial_link))
            return begin(url=initial_link)
        link_entry.focus_set()
        return True

    def close_panel() -> None:
        if pending:
            status.set("O roteiro ainda está sendo gerado. Você pode minimizar e aguardar terminar.")
            return
        panel.destroy()

    def generate_link() -> None:
        begin(url=link.get())

    def attach_to_edit() -> None:
        if use_for_edit is not None and edit_source is not None and not pending and use_for_edit(edit_source):
            panel.withdraw()

    def copy_script() -> None:
        if not script_text or pending:
            return
        try:
            panel.clipboard_clear()
            panel.clipboard_append(script_text)
            status.set("Roteiro copiado. Cole em uma mensagem para encaminhar.")
        except tk.TclError:
            status.set("Não consegui copiar agora. Selecione o texto do roteiro e copie manualmente.")

    def link_action(save: bool) -> None:
        from reels_links import LinkReferenceError, link_from_paste
        try:
            correct = link_from_paste(link.get())
            if save:
                config.write_text(correct + "\n", encoding="utf-8")
                status.set("Link guardado para a próxima vez que você abrir o app.")
            else:
                browse_link(correct)
                status.set("Link aberto no navegador.")
        except (OSError, ValueError, LinkReferenceError) as exc:
            messagebox.showinfo("Referência", str(exc), parent=panel)

    def open_music(url: str) -> None:
        try:
            browse_link(url)
        except OSError as exc:
            messagebox.showinfo("Faixa da referência", str(exc), parent=panel)

    def apply_audio() -> None:
        if chosen is None or use_sound is None:
            return
        if not chosen.is_file():
            status.set("O vídeo salvo não está mais no local original.")
        elif use_sound(chosen):
            status.set("Áudio escolhido para o próximo Reel. Se o vídeo tiver fala, ela também será usada.")

    def separate_audio() -> None:
        if chosen is None or separate_sound is None:
            return
        if not chosen.is_file():
            status.set("O vídeo salvo não está mais no local original.")
        elif separate_sound(chosen):
            panel.destroy()
        else:
            status.set("Espere o trabalho atual terminar antes de separar o áudio.")

    def select_local() -> None:
        if pending:
            return
        saved = root / "Referencias"
        found = filedialog.askopenfilename(parent=panel, title="Escolha a referência salva no computador",
                                           initialdir=saved if saved.is_dir() else None,
                                           filetypes=[("Vídeos MP4 e MOV", ("*.mp4", "*.mov"))])
        if not found:
            return
        begin(video=found)

    def poll() -> None:
        nonlocal pending, poll_id, script_text, browser_link
        if closed:
            return
        while True:
            try:
                kind, value = events.get_nowait()
            except Empty:
                break
            if kind == "progress":
                status.set(value)
            elif kind == "browser_download":
                token, path = value
                if token is not browser_watch:
                    continue
                stop_watching()
                if path is not None:
                    begin(video=path)
                else:
                    status.set("Nenhum download desse Reel foi encontrado no Chrome.")
                    show_text("Se o vídeo já está no computador, escolha ‘Analisar vídeo salvo’. "
                              "Se o site disponibilizar o download, você pode abrir o Chrome e tentar novamente.")
                    refresh_controls()
            elif kind in {"done", "error"}:
                pending = False
                panel.reference_running = False
                progress.stop()
                progress.grid_remove()
                if kind == "done":
                    script_text = value
                    show_text(script_text)
                    status.set("Roteiro pronto. Leia abaixo ou clique em Copiar roteiro para encaminhar.")
                else:
                    headline, message, browser_link = value
                    status.set(headline)
                    show_text(message)
                refresh_controls()
        poll_id = panel.after(100, poll)

    def cancel_poll(event) -> None:
        nonlocal closed
        if event.widget is panel:
            closed = True
            stop_watching()
            panel.reference_running = False
            for after_id in (poll_id, kickoff_id, fit_id):
                if after_id is not None:
                    try:
                        panel.after_cancel(after_id)
                    except tk.TclError:
                        pass
            try:
                progress.stop()
            except tk.TclError:
                pass

    header = ttk.Frame(main)
    header.grid(row=0, column=0, sticky="ew", pady=(0, px(10)))
    header.grid_columnconfigure(0, weight=1)
    ttk.Label(header, text="Seu roteiro de gravação", font=theme.TITLE).grid(row=0, column=0, sticky="w")
    theme.autowrap(ttk.Label(header, textvariable=source_text, style="Muted.TLabel", width=1)).grid(
        row=1, column=0, columnspan=2, sticky="ew", pady=(px(3), 0))
    theme.autowrap(ttk.Label(header, textvariable=status, font=theme.BOLD, width=1)).grid(
        row=2, column=0, columnspan=2, sticky="ew", pady=(px(2), 0))
    progress = ttk.Progressbar(main, mode="indeterminate")
    progress.grid(row=1, column=0, sticky="ew", pady=(0, px(8)))
    progress.grid_remove()
    header_actions = ttk.Frame(header)
    header_actions.grid(row=0, column=1, sticky="e", padx=(px(8), 0))
    copy = ttk.Button(header_actions, text="Copiar roteiro", command=copy_script, state="disabled",
                      style="Bg.TButton")
    copy.pack(side="right")
    apply_reference = None
    if use_for_edit is not None:
        apply_reference = ttk.Button(header_actions, text="Usar na edição", command=attach_to_edit,
                                     state="disabled", style="Bg.TButton")
        apply_reference.pack(side="right", padx=(0, px(6)))
    guide_frame = ttk.Frame(main)
    guide_frame.grid(row=2, column=0, sticky="nsew")
    guide_frame.grid_columnconfigure(0, weight=1)
    guide_frame.grid_rowconfigure(0, weight=1)
    notes = tk.Text(guide_frame, wrap="word", state="disabled", width=1, height=1)
    theme.text_widget(notes)
    notes.configure(padx=px(14), pady=px(12), spacing1=px(2), spacing3=px(2))
    notes.grid(row=0, column=0, sticky="nsew")
    scroll = ttk.Scrollbar(guide_frame, orient="vertical", command=notes.yview)
    scroll.grid(row=0, column=1, sticky="ns", padx=(px(4), 0))
    notes.configure(yscrollcommand=theme.autoscroll(scroll, notes))
    show_text("Cole o link do vídeo (Instagram, TikTok, YouTube, Facebook, Pinterest ou X) ou escolha um vídeo salvo. "
              "O app baixa o vídeo quando ele está disponível sem login e cria um roteiro por cena.")

    card = theme.Card(main)
    card.grid(row=3, column=0, sticky="ew", pady=(px(10), 0))
    inputs = card.body
    inputs.grid_columnconfigure(0, weight=1)
    ttk.Label(inputs, text="Cole o link do vídeo", style="Card.TLabel", font=theme.BOLD).grid(
        row=0, column=0, sticky="w")
    link_entry = ttk.Entry(inputs, textvariable=link, font=theme.BODY)
    link_entry.grid(row=1, column=0, sticky="ew", padx=(0, px(8)), pady=px(8))
    paste = bind_reference_paste(link_entry, link, generate_link, status.set)
    paste_button = ttk.Button(inputs, text="Colar link", command=paste, style="Ghost.TButton")
    paste_button.grid(row=0, column=1, sticky="e")
    link_entry.bind("<Return>", lambda _event: generate_link())
    accent = theme.photo(panel, theme.rounded(px(200), px(36), px(9), theme.ACCENT))
    accent_off = theme.photo(panel, theme.rounded(px(200), px(36), px(9), theme.ACCENT_OFF))
    generate = tk.Button(inputs, text="Gerar roteiro do link", command=generate_link, image=accent,
                         compound="center", font=theme.BOLD, bg=theme.CARD, fg=theme.ON_ACCENT,
                         activebackground=theme.CARD, activeforeground=theme.ON_ACCENT,
                         disabledforeground=theme.ON_ACCENT_OFF, relief="flat", borderwidth=0, padx=0, pady=0,
                         highlightthickness=2, highlightbackground=theme.CARD, highlightcolor=theme.RING,
                         cursor="hand2")
    generate.images = (accent, accent_off)
    generate.bind("<Return>", lambda _event: generate.invoke())
    generate.grid(row=1, column=1, sticky="e")

    def paint_generate() -> None:
        generate.configure(image=generate.images[pending], disabledforeground=theme.ON_ACCENT_OFF)

    def repaint_generate(_event=None) -> None:
        accent.paste(theme.rounded(px(200), px(36), px(9), theme.ACCENT))
        accent_off.paste(theme.rounded(px(200), px(36), px(9), theme.ACCENT_OFF))
        paint_generate()

    generate.bind("<<ReelsTheme>>", repaint_generate)

    pick = ttk.Button(inputs, text="Analisar vídeo salvo", command=select_local)
    pick.grid(row=2, column=0, sticky="w", padx=(0, px(6)))
    play = ttk.Button(inputs, text="Assistir à referência", state="disabled", command=lambda: preview(chosen))
    play.grid(row=2, column=1, sticky="e")
    extras = ttk.Frame(main)
    extras_open = False

    def toggle_extras() -> None:
        nonlocal extras_open
        extras_open = not extras_open
        if extras_open:
            extras.grid(row=5, column=0, sticky="ew", pady=(px(8), 0))
            panel.after(250, lambda: page.canvas.yview_moveto(1) if page.winfo_exists() else None)
            extras_button.configure(text="Ocultar áudio e opções do link")
        else:
            extras.grid_remove()
            extras_button.configure(text="Áudio e opções do link")
        fit_after_layout()

    extras_button = ttk.Button(main, text="Áudio e opções do link", command=toggle_extras, style="Bg.TButton")
    extras_button.grid(row=4, column=0, sticky="w", pady=(px(10), 0))
    line = ttk.Frame(extras)
    line.pack(fill="x", pady=(0, px(6)))
    ttk.Button(line, text="Abrir no navegador", style="Bg.TButton", command=lambda: link_action(False)).grid(
        row=0, column=0, sticky="w", padx=(0, px(6)))
    ttk.Button(line, text="Guardar link", style="Bg.TButton", command=lambda: link_action(True)).grid(
        row=0, column=1, sticky="w")
    browser_download = ttk.Button(line, text="Abrir no Chrome para baixar", style="Bg.TButton",
                                  command=watch_chrome)
    browser_download.grid(row=1, column=0, sticky="w", pady=(px(6), 0), columnspan=2)
    track_info = ttk.Frame(extras)
    ttk.Label(track_info, text=f"Faixa encontrada: {KNOWN_TRACK}", font=theme.SUBTITLE).pack(anchor="w")
    track_actions = ttk.Frame(track_info)
    track_actions.pack(anchor="w", pady=(px(4), 0))
    for title, url in (("Áudio no Instagram", INSTAGRAM_AUDIO), ("Ouvir no Spotify", SPOTIFY_AUDIO),
                       ("Apple Music / iTunes", APPLE_MUSIC_RELEASE)):
        ttk.Button(track_actions, text=title, style="Bg.TButton",
                   command=lambda target=url: open_music(target)).pack(side="left", padx=(0, px(6)))

    def show_track(*_args):
        nonlocal browser_link
        if browser_link is not None and browser_link != chrome_reel_url(link.get()):
            stop_watching()
            browser_link = None
            refresh_controls()
        if known_music(link.get()):
            track_info.pack(fill="x", pady=(0, 7))
        else:
            track_info.pack_forget()
        if extras_open:
            fit_after_layout()

    link.trace_add("write", show_track)
    show_track()
    line = ttk.Frame(extras)
    line.pack(fill="x", pady=(px(3), 0))
    line.grid_columnconfigure(0, weight=1)
    line.grid_columnconfigure(1, weight=1)
    if use_sound is not None:
        sound = ttk.Button(line, text="Usar áudio no meu Reel", state="disabled", command=apply_audio,
                           style="Bg.TButton")
        sound.grid(row=1, column=0, sticky="w", padx=(0, 6))
    if separate_sound is not None:
        stems = ttk.Button(line, text="Separar música e voz", state="disabled", command=separate_audio,
                           style="Bg.TButton")
        stems.grid(row=1, column=1, sticky="w")
    refresh_controls()
    poll_id = panel.after(100, poll)
    panel.bind("<Destroy>", cancel_poll, add="+")
    panel.protocol("WM_DELETE_WINDOW", close_panel)
    panel.use_reference = use_reference
    if initial_video is not None:
        kickoff_id = panel.after_idle(lambda: begin(video=initial_video))
    elif initial_link is not None:
        kickoff_id = panel.after_idle(lambda: begin(url=initial_link))
    return panel
