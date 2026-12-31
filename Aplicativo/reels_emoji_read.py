"""Recognize bounded, repeated emoji next to captions using only local images."""

from collections import Counter, defaultdict
from functools import lru_cache
import os
from pathlib import Path
import re


# Single glyphs can be rendered in color from the Windows system font without
# downloading an emoji library. Unknown or ambiguous shapes stay untouched.
_COMMON = "❤💔💖💕💙💜😊😀😂🤣😭😍😅😉😎😢😡😳🤔🥺👍👏🙏👋✋🙌🙋🙆👌🔥✨⭐"
_SKIN_TONES = "🏻🏼🏽🏾🏿"
_RAISING_MAN = "🙋🏻‍♂️"
_WORDS = re.compile(r"\w+")
_SIZE = 21


def _words(text: str) -> tuple[str, ...]:
    return tuple(_WORDS.findall(text.casefold()))


def _font_signatures():
    return _load_font_signatures(str(Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "seguiemj.ttf"))


@lru_cache(maxsize=2)
def _load_font_signatures(path: str):
    from PIL import Image, ImageDraw, ImageFont
    import numpy as np

    try:
        font = ImageFont.truetype(path, 84)
    except (OSError, ValueError):
        return ()
    signatures = []
    for emoji in _COMMON:
        canvas = Image.new("RGBA", (160, 160))
        try:
            ImageDraw.Draw(canvas).text((22, 25), emoji, font=font, embedded_color=True)
        except (OSError, ValueError):
            continue
        bbox = canvas.getbbox()
        if bbox is None:
            continue
        canvas = canvas.crop(bbox).resize((_SIZE, _SIZE), Image.Resampling.BILINEAR)
        rgb = np.asarray(canvas, dtype=np.int16)
        hsv = np.asarray(canvas.convert("RGB").convert("HSV"), dtype=np.int16)
        opaque = rgb[:, :, 3] > 180
        color = opaque & (hsv[:, :, 1] > 88) & (hsv[:, :, 2] > 122)
        dark = opaque & (rgb[:, :, :3].max(axis=2) < 100)
        if color.sum() < 45:
            continue
        signatures.append((emoji + ("\ufe0f" if emoji == "❤" else ""), hsv[:, :, 0], color, dark, ~opaque))
    return tuple(signatures)


def _man_raising_score(rgb) -> float:
    """Recognize the light skin, dark hair and blue sleeve of the raised-hand man."""
    # Relative sample points cover the raised palm, hair, face and L-shaped
    # shirt. They represent the artwork, not neighboring photo pixels.
    groups = {
        "blue": ((4, 10), (5, 11), (3, 13), (5, 15), (5, 17), (7, 19), (10, 19), (13, 19), (16, 19)),
        "skin": ((4, 4), (5, 5), (4, 6), (10, 9), (12, 9), (9, 12), (12, 13), (14, 13)),
        "hair": ((10, 5), (12, 5), (14, 5), (9, 6), (12, 6), (15, 7)),
    }
    hits = []
    for group, points in groups.items():
        total = 0
        for x, y in points:
            red, green, blue = map(int, rgb[y, x])
            if group == "blue":
                total += blue >= 99 and blue - red >= 36 and blue - green >= 22
            elif group == "skin":
                total += red >= 196 and 15 <= red - green <= 74 and green - blue >= 11
            else:
                total += max(red, green, blue) <= 106
        hits.append(total / len(points))
    if min(hits) < .72:
        return 0.0
    return sum(hits) / len(hits)


def _common_scores(rgb, hsv, signatures):
    import numpy as np

    hue, saturation, value = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    vibrant = (saturation > 70) & (value > 112)
    dark = rgb.max(axis=2) < 106
    scores = []
    for emoji, template_hue, colored, black, outside in signatures:
        delta = np.abs(hue - template_hue)
        matched = (np.minimum(delta, 255 - delta) < 24) & vibrant
        color_fit = matched[colored].mean()
        if color_fit < .82:
            continue
        # A yellow garment or a red background must not become an emoji.
        # Check glyph features and silhouettes, including empty corners.
        leak = matched[outside].mean() if outside.sum() else 0.0
        if leak > .31:
            continue
        black_fit = dark[black].mean() if black.sum() >= 6 else color_fit
        if black_fit < .45:
            continue
        score = .76 * color_fit + .19 * black_fit + .05 * (1 - leak)
        if score >= .89:
            scores.append((emoji, score))
    return scores


def _adjacent_scores(image, bounds, side: str, signatures):
    from PIL import Image
    import numpy as np

    x, top, right, bottom = bounds
    height = bottom - top
    if not 13 <= height <= image.height * .17:
        return {}
    scores = {}
    for size_ratio in (.84, .94, 1.0, 1.06, 1.15, 1.24):
        size = round(size_ratio * height)
        for gap_ratio in (.08, .18, .28, .30, .38):
            gap = round(gap_ratio * height)
            left = x - gap - size if side == "left" else right + gap
            if left < 0 or left + size > image.width:
                continue
            for shift in (-.05, 0.0, .08, .15):
                y = round((top + bottom - size) / 2 + height * shift)
                if y < 0 or y + size > image.height:
                    continue
                patch = image.crop((left, y, left + size, y + size)).resize((_SIZE, _SIZE), Image.Resampling.BILINEAR)
                rgb = np.asarray(patch, dtype=np.int16)
                raising = _man_raising_score(rgb)
                if raising >= .90:
                    scores[_RAISING_MAN] = max(scores.get(_RAISING_MAN, 0.0), .96 + .04 * raising)
                hsv = np.asarray(patch.convert("HSV"), dtype=np.int16)
                for emoji, score in _common_scores(rgb, hsv, signatures):
                    scores[emoji] = max(scores.get(emoji, 0.0), float(score))
    return scores


def _line_bounds(ocr_frames: list, dimensions: dict, goal: list, folder: Path) -> dict:
    from statistics import median

    known = defaultdict(list)
    for frame in ocr_frames:
        name = frame["name"]
        _, sequence, variant = Path(name).stem.split("_", 2)
        original = f"ocr_{sequence}_color.png"
        if not (folder / original).is_file():
            continue
        width, height = dimensions[name]
        target_width, target_height = dimensions[original]
        for line in frame["lines"]:
            key = _words(line["text"])
            if key not in goal or not key:
                continue
            index = goal.index(key)
            bounds = [float(line[axis]) * (target_width / width if axis in {"x", "right"} else target_height / height)
                      for axis in ("x", "y", "right", "bottom")]
            if bounds[2] <= bounds[0] or bounds[3] <= bounds[1]:
                continue
            known[(sequence, index)].append((variant, bounds))
    result = {}
    for key, observations in known.items():
        color = [bounds for variant, bounds in observations if variant == "color"]
        sources = color or [bounds for _, bounds in observations]
        result[key] = tuple(round(median(column)) for column in zip(*sources))
    return result


def recover_caption_emojis(ocr_frames: list, dimensions: dict, caption: str, folder: Path) -> str:
    """Return OCR text with confidently repeated emoji beside known text lines."""
    if not caption:
        return caption
    try:
        from PIL import Image

        lines = caption.splitlines()
        known = _line_bounds(ocr_frames, dimensions, [_words(line) for line in lines], folder)
        signatures = _font_signatures()
        appearances = defaultdict(Counter)
        for (sequence, index), bounds in known.items():
            # Preserve any Unicode emoji already recovered by the OCR.
            if any(char in _COMMON or char in _SKIN_TONES or ord(char) >= 0x1F300 for char in lines[index]):
                continue
            with Image.open(folder / f"ocr_{sequence}_color.png") as source:
                image = source.convert("RGB")
            for side in ("left", "right"):
                scores = sorted(_adjacent_scores(image, bounds, side, signatures).items(), key=lambda item: -item[1])
                if not scores:
                    continue
                margin = .030 if scores[0][1] >= .94 else .055
                if len(scores) == 1 or scores[0][1] - scores[1][1] >= margin:
                    appearances[(index, side)][scores[0][0]] += 1
        for (index, side), observed in appearances.items():
            candidates = observed.most_common(2)
            if candidates[0][1] < 2 or (len(candidates) > 1 and candidates[0][1] == candidates[1][1]):
                continue
            emoji = candidates[0][0]
            lines[index] = f"{emoji} {lines[index]}" if side == "left" else f"{lines[index]} {emoji}"
        return "\n".join(lines)
    except (ImportError, KeyError, OSError, TypeError, ValueError):
        return caption
