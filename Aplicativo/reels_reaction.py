"""Replace the opening shot of a reference with a photo and keep its reaction."""

from contextlib import ExitStack
from pathlib import Path
import shutil
import subprocess
import tempfile
from uuid import uuid4

from reels_caption_options import CaptionOptions, apply_caption_options


class ReactionUnavailable(ValueError):
    def __init__(self, message: str, profile: dict):
        super().__init__(message)
        self.profile = profile


def _ass_color(rgb: tuple[int, int, int]) -> str:
    red, green, blue = rgb
    return f"&H00{blue:02X}{green:02X}{red:02X}"


def _caption_file(path: Path, lines: list[str], seconds: float, style: dict, position: tuple[int, int]) -> None:
    from editar_reels import ass_text, ass_time

    text = r"\N".join(ass_text(part) for part in lines)
    font, size = style["font"], style["size1080"]
    primary, outline = _ass_color(style["primary_rgb"]), _ass_color(style["outline_rgb"])
    bold, italic = -int(style["bold"]), -int(style["italic"])
    edge, shadow = style["outline1080"], style["shadow1080"]
    scale_x = style.get("scale_x", 100)
    x, y = position
    path.write_text(
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\n"
        "ScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Abertura,{font},{size},{primary},{primary},{outline},&H80000000,"
        f"{bold},{italic},0,0,{scale_x},100,0,0,1,{edge:.2f},{shadow:.2f},5,90,90,0,1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        f"Dialogue: 0,0:00:00.00,{ass_time(seconds)},Abertura,,0,0,0,,"
        + rf"{{\pos({x},{y})}}" + text + "\n",
        encoding="utf-8-sig",
    )


FADE_FRAMES = 9  # 0,3 s: a troca fica suave sem atrasar a reação


def _reference_frame(encoder: str, source: Path, seconds: float) -> bytes:
    width, height = 90, 160
    fit = f"scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2"
    frame = subprocess.run([encoder, "-v", "error", "-nostdin", "-protocol_whitelist", "file,pipe",
                            "-ss", f"{seconds:.6f}", "-i", str(source), "-map", "0:V:0",
                            "-frames:v", "1", "-vf", fit, "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                           capture_output=True, check=True, timeout=15,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    if len(frame) != width * height:
        raise ValueError("Não consegui ler um quadro da referência.")
    return frame


def _matches_photo_reaction(encoder: str, source: Path, first: float, duration: float) -> bool:
    """Recognize a still opening followed by a different, moving visual."""
    rest = duration - first
    if first < 0.75 or rest < 0.75:
        return False
    try:
        opening = [_reference_frame(encoder, source, first * part) for part in (.15, .50, .85)]
        reaction = [_reference_frame(encoder, source, first + rest * part) for part in (.09, .52, .82)]
    except (OSError, ValueError, subprocess.SubprocessError):
        return False

    def difference(a, b):
        return sum(abs(x - y) for x, y in zip(a, b)) / len(a)

    return (max(difference(opening[0], frame) for frame in opening[1:]) <= 4
            and difference(opening[-1], reaction[0]) >= 18
            and max(difference(reaction[0], frame) for frame in reaction[1:]) >= 2)


def _transition_frames(encoder: str, source: Path, photo: Path, cut: float) -> int:
    from PIL import Image, ImageChops, ImageOps, ImageStat

    width, height = 90, 160
    try:
        data = _reference_frame(encoder, source, cut + 0.02)
        with Image.open(photo) as image:
            opening = ImageOps.fit(image, (width, height), method=Image.Resampling.BILINEAR).convert("L")
        following = Image.frombytes("L", (width, height), data)
        brightness = abs(ImageStat.Stat(opening).mean[0] - ImageStat.Stat(following).mean[0])
        difference = ImageStat.Stat(ImageChops.difference(opening, following)).mean[0]
        return FADE_FRAMES if brightness >= 28 or difference >= 40 else 0
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0


def render_photo_reaction(root: Path, photo: Path, reference: Path | str, output: Path, caption: str | None,
                          report, *, frame_progress=None, resolution: str = "1080p",
                          match_caption_style: bool = True, require_photo_reaction: bool | None = None,
                          caption_options: CaptionOptions | None = None, live: Path | None = None,
                          review_caption=None, transition: str = "auto") -> Path:
    """Replace the opening. A None caption selects automatic detection and reading."""
    from editar_reels import (FPS, SAMPLE_RATE, color_conversion, export_dimensions, ffmpeg, ffmpeg_render_progress,
                             stream, validate_output)
    from reels_links import local_reference
    from reels_photos import normalize_photo
    from reels_reference import _probe, build_editing_profile

    root = Path(root).resolve(strict=True)
    output = Path(output)
    width, height = export_dimensions(resolution)
    if output.exists():
        raise FileExistsError("Já existe um vídeo pronto com esse nome. Escolha outro nome.")
    if caption is not None and len(caption) > 170:
        raise ValueError("Use uma legenda de abertura com até 170 caracteres.")
    tools = root / "Ferramentas" / "ffmpeg"
    encoder, inspector = (str(tools / item) for item in ("ffmpeg.exe", "ffprobe.exe"))
    temp = root / "Temp"
    temp.mkdir(exist_ok=True)
    if temp.resolve() != temp:
        raise ValueError("A pasta temporária precisa ficar dentro da pasta do Reels Studio.")

    with ExitStack() as stack:
        work = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="foto_reacao_", dir=temp)))
        source = (reference if isinstance(reference, Path)
                  else stack.enter_context(local_reference(root, reference, report)))
        profile = build_editing_profile(source, root, report)
        seconds = profile.get("reference_seconds")
        shots = profile["scene_seconds"]
        if seconds is None or len(shots) < 2:
            raise ReactionUnavailable("A referência precisa ter uma abertura e um corte para a reação.", profile)
        total = round(seconds * FPS)
        cut = round(shots[0] * FPS)
        if not round(0.4 * FPS) <= cut <= total - round(0.4 * FPS):
            raise ReactionUnavailable("A referência precisa ter duas partes com pelo menos 0,4 segundo cada.", profile)

        first = cut / FPS
        automatic = require_photo_reaction if require_photo_reaction is not None else caption is None
        if automatic and not _matches_photo_reaction(encoder, source, first, total / FPS):
            raise ReactionUnavailable("A referência segue outro formato de edição.", profile)
        samples = total * (SAMPLE_RATE // FPS)
        normalized = normalize_photo(photo, work / "foto.png")
        # Transição escolhida no app; "auto" mede se a troca é brusca, como sempre.
        chosen = {"suave": "fade", "escurecer": "fadeblack", "clarear": "fadewhite", "deslizar": "slideleft",
                  "zoom": "zoomin"}.get(transition)
        if transition == "auto":
            fade = _transition_frames(encoder, source, normalized, first)
        else:
            fade = min(12, cut - 1, total - cut - 1) if chosen else 0
        caption_position = []
        if caption is None:
            from reels_caption_read import read_opening_caption

            report("Lendo a legenda de abertura da referência…")
            caption = read_opening_caption(root, source, first, work, position=caption_position)
            if not caption:
                report("O texto da abertura não ficou legível. Mantendo a foto e a reação.")
            elif review_caption is not None:
                from reels_caption_read import doubtful_words

                if doubtful_words(caption):
                    report("Uma palavra da legenda pode estar errada. Confira antes de continuar.")
                    caption = review_caption(caption, first)
        opening_text = caption.strip()
        emoji_caption = None
        if opening_text:
            from reels_caption_placement import place_caption
            from reels_caption_style import _fallback, estimate_style
            from reels_emoji_render import render_emoji_caption

            if match_caption_style:
                report("Conferindo a letra da referência e o espaço livre na foto…")
                style = estimate_style(root, source, first, work, opening_text)
            else:
                report("Ajustando a posição da legenda na foto…")
                style = _fallback("Estilo do Reels Studio selecionado.")
            if caption_options is not None and caption_options.has_overrides:
                style = apply_caption_options(style, caption_options)
            lines = [part.strip() for part in opening_text.splitlines() if part.strip()]
            anchor = caption_options.anchor if caption_options is not None else None
            preferred = style.get("center1080")
            if preferred is None and match_caption_style and caption_position:
                preferred = caption_position[0]
            position = anchor or place_caption(root, normalized, work, font=style["font"], size=style["size1080"],
                                               lines=lines, preferred=preferred or (540, 1080),
                                               scale_x=style.get("scale_x", 100),
                                               **({"keep": True} if preferred is not None else {}))
            emoji_overlay = work / "abertura_emoji.png"
            if render_emoji_caption(emoji_overlay, lines, style, position, width=width, height=height):
                emoji_caption = emoji_overlay
                report("Preparando a legenda de abertura…")
            else:
                _caption_file(work / "abertura.ass", lines, first + fade / FPS, style, position)
            placement = "Posição escolhida no app." if anchor else "Posição ajustada à foto."
            report(f"Fonte da abertura: {style['font']}. {placement}")
        info = _probe(source, tools)
        motion = stream(info, "video")
        color = color_conversion(encoder, motion, source.name)
        cover = (f"scale={width}:{height}:force_original_aspect_ratio=increase:force_divisible_by=2,"
                 f"crop={width}:{height},setsar=1")
        fit = (f"scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
               f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1")
        intro_frames = cut + fade
        if fade:
            join = f"[intro][reaction]xfade=transition={chosen or 'fade'}:duration={fade/FPS:.9f}:offset={first:.9f}"
            report("Suavizando a mudança brusca entre a foto e a reação…")
        else:
            join = "[intro][reaction]concat=n=2:v=1:a=0"
        if any(track.get("codec_type") == "audio" for track in info["streams"]):
            audio = f"[1:a:0]aresample={SAMPLE_RATE}:async=1:first_pts=0,"
        else:
            audio = f"anullsrc=r={SAMPLE_RATE}:cl=stereo,"
        intro = f"[0:v]trim=end_frame={intro_frames},setpts=N/({FPS}*TB),{cover},format=yuv420p"
        if emoji_caption is not None:
            intro += f"[foto];[foto][2:v:0]overlay=enable='lt(n,{intro_frames})':format=auto,format=yuv420p"
        elif opening_text:
            intro += ",ass=filename=abertura.ass"
        filters = (
            f"{intro},settb=1/{FPS},setpts=N[intro];"
            f"[1:V:0]fps=fps={FPS}:start_time=0,trim=start_frame={cut}:end_frame={total},"
            f"setpts=N/({FPS}*TB),{color},{fit},format=yuv420p,settb=1/{FPS},setpts=N[reaction];"
            f"{join},tpad=stop_mode=clone:stop=2,trim=end_frame={total},setsar=1[v];"
            f"{audio}apad=whole_len={samples},atrim=end_sample={samples},asetpts=N/SR/TB[a]"
        )
        staged = work / "reacao.mp4"
        report(f"Montando a foto de abertura por {first:.1f} s e o trecho da referência…")
        command = ["-loop", "1", "-framerate", str(FPS), "-t", f"{intro_frames/FPS:.9f}", "-i", normalized,
                   "-protocol_whitelist", "file,pipe", "-i", source]
        if emoji_caption is not None:
            command.extend(["-i", emoji_caption])
        command.extend(["-filter_complex", filters, "-map", "[v]", "-map", "[a]",
                   "-t", f"{total/FPS:.9f}", "-c:v", "libx264", "-crf", "20", "-preset", "fast", "-threads", "4",
                   "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-ar", str(SAMPLE_RATE),
                   "-ac", "2", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
                   "-color_range", "tv", "-movflags", "+faststart", staged])
        if frame_progress is None:
            ffmpeg(encoder, command, cwd=work)
        else:
            ffmpeg_render_progress(encoder, command, total, cwd=work, report=frame_progress, live=live)
        report("Conferindo o vídeo pronto…")
        validate_output(inspector, encoder, staged, total, resolution=resolution)
        output.parent.mkdir(exist_ok=True)
        partial = output.with_name(f".reels_reacao_{uuid4().hex}.tmp")
        try:
            with staged.open("rb") as source_file, partial.open("xb") as output_file:
                shutil.copyfileobj(source_file, output_file)
            if partial.stat().st_size != staged.stat().st_size:
                raise OSError("A cópia do vídeo na pasta Prontos ficou incompleta.")
            # Creating the file in Prontos gives it that folder's access permissions.
            partial.rename(output)
        finally:
            partial.unlink(missing_ok=True)
    return output
