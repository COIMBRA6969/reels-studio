"""Render opening captions with local vector color emoji for FFmpeg overlay."""

from collections import defaultdict, deque
from functools import lru_cache
from io import BytesIO
import os
from pathlib import Path
from struct import error as StructError
from struct import iter_unpack, pack, pack_into, unpack_from

import reels_emoji


def _u16(data: bytes, offset: int) -> int:
    return unpack_from(">H", data, offset)[0]


def _u32(data: bytes, offset: int) -> int:
    return unpack_from(">I", data, offset)[0]


def _coverage(data: bytes, offset: int) -> list[int]:
    count = _u16(data, offset + 2)
    if _u16(data, offset) == 1:
        return [_u16(data, offset + 4 + index * 2) for index in range(count)]
    ranges = [unpack_from(">HHH", data, offset + 4 + index * 6) for index in range(count)]
    return [value for first, last, _ in ranges for value in range(first, last + 1)]


@lru_cache(maxsize=1)
def _emoji_font(font: Path):
    """Read the installed font's Unicode map and its compound-emoji ligatures."""
    data = font.read_bytes()
    directory = {data[pos:pos + 4]: pos for pos in range(12, 12 + _u16(data, 4) * 16, 16)}
    base = _u32(data, directory[b"cmap"] + 8)
    subtables = range(base + 4, base + 4 + _u16(data, base + 2) * 8, 8)
    cmap = next((base + _u32(data, pos + 4) for pos in subtables
                 if _u16(data, base + _u32(data, pos + 4)) == 12), None)
    if cmap is None:
        raise ValueError("A fonte local não tem mapa Unicode completo.")
    codepoints = {}
    for index in range(_u32(data, cmap + 12)):
        first, last, glyph = unpack_from(">III", data, cmap + 16 + index * 12)
        codepoints.update((value, glyph + value - first) for value in range(first, last + 1))

    ligatures = defaultdict(list)
    gsub = _u32(data, directory[b"GSUB"] + 8)
    lookup_list = gsub + _u16(data, gsub + 8)
    for lookup_index in range(_u16(data, lookup_list)):
        lookup = lookup_list + _u16(data, lookup_list + 2 + lookup_index * 2)
        for index in range(_u16(data, lookup + 4)):
            kind = _u16(data, lookup)
            subtable = lookup + _u16(data, lookup + 6 + index * 2)
            if kind == 7:  # Extension lookup in Segoe UI Emoji.
                kind = _u16(data, subtable + 2)
                subtable += _u32(data, subtable + 4)
            if kind != 4 or _u16(data, subtable) != 1:
                continue
            for index, glyph in enumerate(_coverage(data, subtable + _u16(data, subtable + 2))):
                group = subtable + _u16(data, subtable + 6 + index * 2)
                for member in range(_u16(data, group)):
                    rule = group + _u16(data, group + 2 + member * 2)
                    count = _u16(data, rule + 2)
                    if count > 1:
                        tail = tuple(_u16(data, rule + 4 + index * 2) for index in range(count - 1))
                        ligatures[glyph].append((tail, _u16(data, rule)))
    return data, directory[b"cmap"], codepoints, ligatures


def _shape_emoji(text, codepoints, ligatures):
    initial = tuple(codepoints.get(ord(char), 0) for char in text if char not in "\ufe0e\ufe0f")
    if not initial or not initial[0]:
        return 0
    pending = deque([initial])
    seen = {initial}
    while pending and len(seen) <= 96:
        glyphs = pending.popleft()
        if len(glyphs) == 1:
            return glyphs[0]
        for index, glyph in enumerate(glyphs):
            for tail, combined in ligatures.get(glyph, ()):
                end = index + len(tail) + 1
                if glyphs[index + 1:end] == tail:
                    candidate = glyphs[:index] + (combined,) + glyphs[end:]
                    if candidate not in seen:
                        seen.add(candidate)
                        pending.append(candidate)
    # Older Windows fonts may not have the complete sequence.
    return 0


def _mapped_font(data: bytes, cmap_record: int, glyphs: dict[str, int]) -> BytesIO:
    """Expose shaped glyphs through a private cmap without changing host fonts.

    Pillow on Windows can paint COLR glyphs even when its build lacks shaping.
    A memory-only cmap lets it paint the compound as a single color glyph.
    """
    groups = b"".join(pack(">III", 0xE000 + index, 0xE000 + index, glyph)
                      for index, glyph in enumerate(glyphs.values()))
    cmap = pack(">HHHHIHHIII", 0, 1, 3, 10, 12, 12, 0, 16 + len(groups), 0, len(glyphs)) + groups
    while len(cmap) % 4:
        cmap += b"\0"
    checksum = sum(item[0] for item in iter_unpack(">I", cmap)) & 0xFFFFFFFF
    font = bytearray(data)
    font.extend(b"\0" * (-len(font) % 4))
    pack_into(">III", font, cmap_record + 4, checksum, len(font), 28 + len(groups))
    font.extend(cmap)
    return BytesIO(font)


def _emoji_clusters(lines: list[str]) -> list[str]:
    import regex

    pictograph = regex.compile(r"\p{Extended_Pictographic}|\p{Emoji_Presentation}|\u20e3")
    return list(dict.fromkeys(cluster for line in lines for cluster in regex.findall(r"\X", line)
                              if pictograph.search(cluster) and "\ufe0e" not in cluster))


def _color_glyphs(clusters, size, sprites):
    from PIL import Image, ImageDraw, ImageFont

    font_root = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    painted = {}
    for cluster, sprite in (sprites or {}).items():
        if cluster in clusters:
            try:
                with Image.open(sprite) as source:
                    painted[cluster] = source.convert("RGBA")
            except OSError:
                continue
    for cluster in clusters:  # figurinhas atuais; a fonte do Windows só entra no que faltar
        if cluster not in painted and (current := reels_emoji.image(cluster)) is not None:
            painted[cluster] = reels_emoji.fit(cluster, size) if max(current.size) < size else current.copy()
    missing = [item for item in clusters if item not in painted]
    if missing:
        try:
            data, record, codepoints, ligatures = _emoji_font(font_root / "seguiemj.ttf")
            glyphs = {item: glyph for item in missing if (glyph := _shape_emoji(item, codepoints, ligatures))}
            if glyphs:
                font = ImageFont.truetype(_mapped_font(data, record, glyphs), size=size)
                for index, cluster in enumerate(glyphs):
                    symbol = chr(0xE000 + index)
                    left, top, right, bottom = font.getbbox(symbol)
                    if right <= left or bottom <= top:
                        continue
                    image = Image.new("RGBA", (right - left + 4, bottom - top + 4))
                    ImageDraw.Draw(image).text((2 - left, 2 - top), symbol, font=font,
                                               embedded_color=True, fill="white")
                    if (box := image.getbbox()) is not None:
                        painted[cluster] = image.crop(box)
        except (KeyError, OSError, StructError, ValueError):
            pass
    for glyph in painted.values():
        glyph.thumbnail((round(size * 1.08), size), Image.Resampling.LANCZOS)
    return painted


def _caption_face(style, size):
    from reels_caption_placement import _font
    from reels_caption_style import FACES, load_face

    faces = [filename for filename, family, _, bold, italic in FACES
             if family == style["font"] and bold == style["bold"] and italic == style["italic"]]
    if faces:
        path = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / faces[0]
        try:
            return load_face(str(path), size)
        except OSError:
            pass
    return _font(style["font"], size)


def _runs(line, glyphs):
    import regex

    plain = []
    for cluster in regex.findall(r"\X", line):
        if cluster in glyphs:
            if plain:
                yield "".join(plain), None
                plain.clear()
            yield "", glyphs[cluster]
        else:
            plain.append(cluster)
    if plain:
        yield "".join(plain), None


def render_emoji_caption(path: Path, lines: list[str], style: dict, position: tuple[int, int], *,
                         width: int = 1080, height: int = 1920,
                         sprites: dict[str, Path] | None = None) -> bool:
    """Write a full-frame transparent caption when emoji or a font FFmpeg cannot draw need it."""
    from PIL import Image, ImageDraw
    from reels_caption_style import DRAWN_FONTS, WORD_SPACE, draw_words

    clusters, drawn = _emoji_clusters(lines), style["font"] in DRAWN_FONTS
    if not clusters and not drawn:
        return False
    weight = width / 1080
    nominal = style["size1080"] * weight
    face = _caption_face(style, max(12, round(nominal * .86)))
    glyphs = _color_glyphs(clusters, max(12, round(nominal * .77)), sprites) if clusters else {}
    if not glyphs and not drawn:
        return False
    horizontal = style.get("scale_x", 100) / 100
    padding = max(8, round(nominal * .21))
    edge = round(style["outline1080"] * weight)
    shadow = round(style["shadow1080"] * weight)
    pitch = max(round(nominal * 1.04), max((glyph.height for glyph in glyphs.values()), default=0) + 2 * edge)

    space = WORD_SPACE if drawn else 1.0

    def measure(runs):
        return sum(draw_words(None, (0, 0), text, face, space=space) if glyph is None else glyph.width + round(nominal * .08)
                   for text, glyph in runs)

    max_width = (width * .92 - 2 * padding) / horizontal
    rows = []
    for line in lines:
        current = ""
        for word in line.split():
            proposed = f"{current} {word}" if current else word
            if current and measure(_runs(proposed, glyphs)) > max_width:
                rows.append(list(_runs(current, glyphs)))
                proposed = word
            current = proposed
        if current:
            rows.append(list(_runs(current, glyphs)))
    if not rows:
        return False

    natural_width = round(max(measure(row) for row in rows)) + 2 * padding
    canvas = Image.new("RGBA", (natural_width, (len(rows) + 1) * pitch + 2 * padding))
    draw = ImageDraw.Draw(canvas)
    for index, row in enumerate(rows):
        x = (natural_width - measure(row)) / 2
        baseline = padding + (index + 1) * pitch
        for text, glyph in row:
            if glyph is not None:
                top = baseline - glyph.height + round(nominal * .10)
                canvas.alpha_composite(glyph, (round(x), top))
                x += glyph.width + round(nominal * .08)
            else:
                if shadow:
                    draw_words(draw, (x + shadow, baseline + shadow), text, face, space=space,
                              fill=(0, 0, 0, 128), stroke_width=edge, stroke_fill=(0, 0, 0, 128))
                x += draw_words(draw, (x, baseline), text, face, space=space, fill=tuple(style["primary_rgb"]),
                                stroke_width=edge, stroke_fill=tuple(style["outline_rgb"]))
    box = canvas.getbbox()
    if box is None:
        return False
    caption = canvas.crop(box)
    scaled_width = max(1, round(caption.width * horizontal))
    if scaled_width != caption.width:
        caption = caption.resize((scaled_width, caption.height), Image.Resampling.LANCZOS)
    caption.thumbnail((round(width * .92), round(height * .80)), Image.Resampling.LANCZOS)
    out = Image.new("RGBA", (width, height))
    x = min(width - caption.width, max(0, round(position[0] * weight - caption.width / 2)))
    y = min(height - caption.height, max(0, round(position[1] * height / 1920 - caption.height / 2)))
    out.alpha_composite(caption, (x, y))
    out.save(path, compress_level=2)
    return True
