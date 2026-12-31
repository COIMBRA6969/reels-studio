"""Read stable opening captions with the local Windows OCR engine."""

from base64 import b64encode
from collections import defaultdict
from difflib import SequenceMatcher
import json
import math
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
import unicodedata


BRIGHT_TEXT_VARIANTS = {"bright", "brighter"}
EXPLICIT_URL = re.compile(r"(?:\bhttps?://|\bwww\.)[^\s\"'“”]+", re.IGNORECASE)


# "$e", "LISe" ou "av|sa": sinais de letra lida errado, comuns quando uma aspa encosta na primeira letra.
DOUBTFUL = re.compile(r"\$[a-zà-ÿ]|(?<![^\W\d_])[A-ZÀ-Þ]{2,}[a-zà-ÿ]|[^\W\d_][|\\\[\]{}<>~^_§£€¢¬$][^\W\d_]|"
                      r"[a-zà-ÿ][0-9][a-zà-ÿ]|[a-zà-ÿ][A-ZÀ-Þ]")


def doubtful_words(text: str) -> list[str]:
    """Words that look misread. Links, mentions and hashtags are left out."""
    return [word for word in text.split() if DOUBTFUL.search(word)
            and not re.search(r"^\W*[@#]|://|www\.|\.com", word, re.I)]


def _repair(text: str, readings: list[str], guess: bool = True) -> str:
    """Replace a doubtful word by what the other local readings saw in the same place."""
    lines = text.split("\n")
    plain = lambda word: re.sub(r"\W", "", word.casefold())
    for number, line in enumerate(lines):
        words = line.split()
        for index, word in enumerate(words):
            if not doubtful_words(word):
                continue
            votes = defaultdict(int)
            for reading in readings:
                others = reading.split("\n")
                other = others[number].split() if len(others) == len(lines) else []
                matcher = SequenceMatcher(None, [plain(item) for item in words], [plain(item) for item in other], False)
                for kind, a, b, c, d in matcher.get_opcodes():
                    if kind in {"equal", "replace"} and a <= index < b and b - a == d - c:
                        found = other[c + index - a]
                        if (found != word and not doubtful_words(found)
                                and SequenceMatcher(None, plain(word), plain(found)).ratio() >= .45):
                            votes[found] += 1
            if votes:
                words[index] = max(votes, key=votes.get)
            elif (guess and index == number == 0 and word.startswith("$") and text[-1] in '"”' and text.count('"') % 2):
                words[index] = '"S' + word[1:]
        lines[number] = " ".join(words)
    return "\n".join(lines)


def _caption_groups(lines: list, width: int, height: int) -> list[tuple[str, float, float, float]]:
    located = []
    for line in lines:
        text = " ".join(unicodedata.normalize("NFC", line["text"]).split())
        if len(text) > 2 and text[0] in ('"', '“') and text[-1] in ('"', '”', "'", '’'):
            curly = text[0] == '“' or text[-1] == '”'
            text = '“' + text[1:-1] + '”' if curly else '"' + text[1:-1] + '"'
        left, top, right, bottom = (line[field] for field in ("x", "y", "right", "bottom"))
        center = (left + right) / (2 * width)
        letter_height = (bottom - top) / height
        if (.20 <= center <= .80 and .018 <= letter_height <= .24
                and sum(char.isalnum() for char in text) >= 3):
            located.append((top, bottom, center, letter_height, text))

    groups = []
    for current in sorted(located):
        if groups:
            previous = groups[-1][-1]
            gap = current[0] - previous[1]
            if (len(groups[-1]) < 3 and -.18 <= gap / height <= max(.035, previous[3] * .8)
                    and abs(current[2] - previous[2]) <= .13
                    and .48 <= current[3] / previous[3] <= 2.1):
                groups[-1].append(current)
                continue
        groups.append([current])

    candidates = []
    for group in groups:
        caption = "\n".join(line[4] for line in group)
        if not 6 <= len(caption) <= 170 or len(re.findall(r"\w+", caption)) < 2:
            continue
        center_x = sum(line[2] for line in group) / len(group)
        center_y = (group[0][0] + group[-1][1]) / (2 * height)
        letter_height = max(line[3] for line in group)
        candidates.append((caption, center_x, center_y, letter_height))
    return candidates


def _stable_caption(ocr_frames: list, dimensions: dict[str, tuple[int, int]],
                    position: list[tuple[float, float]] | None = None, guess: bool = True) -> str:
    appearances = defaultdict(list)
    for frame in ocr_frames:
        name = frame["name"]
        _, sequence, variant = Path(name).stem.split("_", 2)
        for caption, x, y, height in _caption_groups(frame["lines"], *dimensions[name]):
            words = tuple(re.findall(r"\w+", caption.casefold()))
            appearances[words].append((sequence, variant, caption, x, y, height))

    best_caption, best_score = "", (0, 0.0)
    best_position = None
    for matches in appearances.values():
        for _, _, text, x, y, height in matches:
            nearby = [match for match in matches if abs(x - match[3]) <= .08 and abs(y - match[4]) <= .08]
            stable = {match[0] for match in nearby}
            score = (len(stable), height - .18 * abs(x - .5))
            if len(stable) < 2 or score <= best_score:
                continue
            # Texture behind lettering may look like extra punctuation. Use the
            # literal text from the cleaner masks only when both masks and
            # multiple sample times agree within the same block of words.
            bright = defaultdict(set)
            visible_urls = set()
            for sequence, variant, caption, _, _, _ in nearby:
                if variant in BRIGHT_TEXT_VARIANTS:
                    bright[caption].add((sequence, variant))
                elif variant == "color":
                    visible_urls.update(EXPLICIT_URL.findall(caption))
            best_reading = 0
            for caption, sightings in bright.items():
                times = {sequence for sequence, _ in sightings}
                variants = {variant for _, variant in sightings}
                if (len(times) >= 2 and variants == BRIGHT_TEXT_VARIANTS and len(sightings) > best_reading
                        and all(url in caption for url in visible_urls)):
                    text, best_reading = caption, len(sightings)
            best_caption, best_score = text, score
            best_position = x, y
    if best_position is not None:
        # The same line may have two readings: trust the one seen in more samples.
        x, y = best_position
        plain = lambda text: re.sub(r"\W", "", text.casefold())
        same = defaultdict(int)
        for matches in appearances.values():
            for match in matches:
                if (abs(x - match[3]) <= .04 and abs(y - match[4]) <= .02
                        and SequenceMatcher(None, plain(match[2]), plain(best_caption), False).ratio() >= .75):
                    same[match[2]] += 1
        if same and max(same.values()) > same[best_caption] and set(EXPLICIT_URL.findall(best_caption)) <= set(
                EXPLICIT_URL.findall(max(same, key=same.get))):
            best_caption = max(same, key=same.get)
    if best_position is not None and doubtful_words(best_caption):
        best_caption = _repair(best_caption, [match[2] for matches in appearances.values() for match in matches
                                              if abs(x - match[3]) <= .08 and abs(y - match[4]) <= .08], guess)
    if position is not None and best_position is not None:
        position.append(best_position)
    return best_caption


def _save_bright_variants(rgb, folder: Path, sequence: int, width_factor: float = 1.5) -> dict[str, tuple[int, int]]:
    from PIL import Image, ImageChops, ImageFilter, ImageOps

    red, green, blue = rgb.split()
    low = ImageChops.darker(ImageChops.darker(red, green), blue)
    high = ImageChops.lighter(ImageChops.lighter(red, green), blue)
    neutral = ImageChops.subtract(high, low).point(lambda value: 255 if value <= 55 else 0)
    dark = rgb.convert("L").point(lambda value: 255 if value < 80 else 0).filter(ImageFilter.MaxFilter(15))
    outlined = ImageChops.multiply(neutral, dark)
    size = (int(rgb.width * width_factor), rgb.height * 3 // 2)
    dimensions = {}
    for variant, threshold in (("bright", 205), ("brighter", 220)):
        mask = ImageChops.multiply(outlined, low.point(lambda value: 255 if value >= threshold else 0))
        path = folder / f"ocr_{sequence}_{variant}.png"
        ImageOps.invert(mask.resize(size, Image.Resampling.LANCZOS)).save(path)
        dimensions[path.name] = size
    return dimensions


def read_opening_caption(root: Path, reference: Path, opening_seconds: float, work: Path, *,
                         position: list[tuple[int, int]] | None = None, guess: bool = True) -> str:
    """Read stable local OCR text and optionally append its anchor on a 1080×1920 canvas."""
    if os.name != "nt" or not math.isfinite(opening_seconds) or opening_seconds <= 0:
        return ""

    from PIL import Image, ImageOps
    from reels_caption_style import _white_edges

    encoder = root / "Ferramentas" / "ffmpeg" / "ffmpeg.exe"
    shell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    helper = Path(__file__).with_name("reels_caption_winrt.ps1")
    options = {"stdin": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
               "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0), "check": True}

    try:
        command = b64encode(helper.read_text(encoding="utf-8").encode("utf-16le")).decode("ascii")
        with TemporaryDirectory(prefix="leitura_legenda_", dir=work) as temporary:
            # The usual center band avoids background lettering. If it is
            # empty, check off-center titles with more space between glyphs.
            for index, (top, height, width_factor) in enumerate(((.22, .60, 1.5), (.055, .30, 2.0), (.64, .32, 2.0))):
                folder = Path(temporary) / str(index)
                folder.mkdir()
                dimensions = {}
                for sequence, ratio in enumerate((.26, .53, .78)):
                    still = folder / f"ocr_{sequence}_color.png"
                    subprocess.run([str(encoder), "-hide_banner", "-v", "error", "-nostdin", "-ss",
                                    f"{opening_seconds * ratio:.6f}", "-protocol_whitelist", "file,pipe",
                                    "-i", str(reference), "-map", "0:V:0", "-frames:v", "1", "-vf",
                                    "scale=720:1280:force_original_aspect_ratio=decrease:force_divisible_by=2,"
                                    f"crop=iw:ih*{height}:0:ih*{top}", "-threads:v", "1", str(still)],
                                   stdout=subprocess.DEVNULL, timeout=4, **options)
                    mask = folder / f"ocr_{sequence}_text.png"
                    with Image.open(still) as image:
                        rgb = image.convert("RGB")
                        ImageOps.invert(_white_edges(rgb)).save(mask)
                        dimensions[still.name] = dimensions[mask.name] = image.size
                        dimensions.update(_save_bright_variants(rgb, folder, sequence, width_factor))

                env = dict(os.environ, REELS_CAPTION_OCR_DIRECTORY=str(folder))
                result = subprocess.run([str(shell), "-NoLogo", "-NoProfile", "-NonInteractive",
                                         "-EncodedCommand", command], stdout=subprocess.PIPE, env=env,
                                        encoding="utf-8-sig", timeout=12, **options)
                frames = json.loads(result.stdout)
                box_position = []
                caption = _stable_caption(frames, dimensions, box_position, **({} if guess else {"guess": False}))
                if not caption:
                    continue
                if position is not None and box_position and index > 0:
                    x, y = box_position[0]
                    position.append((round(x * 1080), round((top + y * height) * 1920)))

                from reels_emoji_read import recover_caption_emojis

                try:
                    return recover_caption_emojis(frames, dimensions, caption, folder)
                except (KeyError, OSError, TypeError, ValueError):
                    return caption
    except (KeyError, OSError, ValueError, TypeError, subprocess.SubprocessError):
        return ""
    return ""
