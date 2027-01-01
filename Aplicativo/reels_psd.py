"""Grava um .psd com camadas, que Photoshop, Photopea, GIMP e outros abrem. Sem tela e sem programa de fora."""
from __future__ import annotations

from dataclasses import dataclass
import io
from pathlib import Path
import struct

from PIL import Image


@dataclass(frozen=True)
class Layer:
    """``picture`` é RGBA. ``shown`` falso: a camada vai com o olhinho desligado."""
    name: str
    picture: Image.Image
    left: int = 0
    top: int = 0
    shown: bool = True


def _rows(plane: Image.Image) -> tuple[bytes, bytes]:
    """(tamanho de cada linha, linhas) em PackBits. O Pillow já comprime assim em TIFF, com uma faixa por linha."""
    box = io.BytesIO()
    plane.save(box, "TIFF", compression="packbits", tiffinfo={278: 1})
    raw = box.getvalue()
    with Image.open(io.BytesIO(raw)) as made:
        places, sizes = made.tag_v2[273], made.tag_v2[279]
    if len(sizes) != plane.height:
        raise OSError("Não consegui preparar o arquivo.")
    return struct.pack(f">{len(sizes)}H", *sizes), b"".join(raw[place:place + size] for place, size in zip(places, sizes))


def _even(data: bytes, step: int = 2) -> bytes:
    return data + b"\0" * (-len(data) % step)


def _record(layer: Layer, sizes: list[int]) -> bytes:
    picture, name = layer.picture, layer.name[:200]
    short = name.encode("latin-1", "replace")[:255]
    pascal = _even(bytes([len(short)]) + short, 4)
    wide = name.encode("utf-16-be") + b"\0\0"
    unicode_name = _even(struct.pack(">I", len(wide) // 2) + wide, 4)
    extra = struct.pack(">II", 0, 0) + pascal + b"8BIMluni" + struct.pack(">I", len(unicode_name)) + unicode_name
    return (struct.pack(">iiiiH", layer.top, layer.left, layer.top + picture.height, layer.left + picture.width, 4)
            + b"".join(struct.pack(">hI", channel, size) for channel, size in zip((-1, 0, 1, 2), sizes))
            + b"8BIMnorm" + bytes([255, 0, 0 if layer.shown else 2, 0]) + struct.pack(">I", len(extra)) + extra)


def write(path: Path, size: tuple[int, int], layers: list[Layer], whole: Image.Image) -> None:
    """``layers``: da de baixo para a de cima. ``whole``: a imagem pronta, para os programas que não leem camadas."""
    records, pixels = [], []
    for layer in layers:
        red, green, blue, clear = layer.picture.convert("RGBA").split()
        packed = [_even(b"\0\1" + b"".join(_rows(plane))) for plane in (clear, red, green, blue)]
        records.append(_record(layer, [len(data) for data in packed]))
        pixels += packed
    info = _even(struct.pack(">h", len(layers)) + b"".join(records) + b"".join(pixels), 4)
    points = struct.pack(">IHHIHH", 72 << 16, 1, 1, 72 << 16, 1, 1)
    extras = b"8BIM" + struct.pack(">HHI", 1005, 0, len(points)) + points
    with open(path, "wb") as out:
        out.write(b"8BPS" + struct.pack(">H6xHIIHH", 1, 3, size[1], size[0], 8, 3))
        out.write(struct.pack(">I", 0) + struct.pack(">I", len(extras)) + extras)
        out.write(struct.pack(">II", len(info) + 8, len(info)) + info + struct.pack(">I", 0))
        flat = [_rows(plane) for plane in whole.convert("RGB").split()]
        out.write(b"\0\1" + b"".join(counts for counts, _data in flat) + b"".join(data for _counts, data in flat))


# ---------------------------------------------------------------- ler
def _plane(data: bytes, wide: int, high: int) -> Image.Image:
    kind, body = struct.unpack(">H", data[:2])[0], data[2:]
    if kind == 1:
        return Image.frombytes("L", (wide, high), body[high * 2:], "packbits", "L")
    if kind in (2, 3):
        import zlib
        body = zlib.decompressobj().decompress(body, wide * high)
        if kind == 3:  # cada ponto guarda só a diferença para o da esquerda
            import numpy as np
            rows = np.frombuffer(body, dtype=np.uint8).reshape(high, wide)
            return Image.fromarray(np.cumsum(rows, axis=1, dtype=np.uint8))
    return Image.frombytes("L", (wide, high), body[:wide * high])


def read(path: Path) -> tuple[tuple[int, int], list[Layer]]:
    """(tamanho, camadas à vista, de baixo para cima). ValueError se o arquivo for de um tipo que não dá para separar."""
    try:
        return _read(Path(path).read_bytes())
    except (struct.error, IndexError, OSError, MemoryError) as error:
        raise ValueError("Não consegui separar as partes deste PSD.") from error


def _read(data: bytes) -> tuple[tuple[int, int], list[Layer]]:
    sign, version, _channels, high, wide, depth, mode = struct.unpack(">4sH6xHIIHH", data[:26])
    if sign != b"8BPS" or version != 1 or depth != 8 or mode != 3 or wide * high > 85_000_000:
        raise ValueError("Este PSD é de um tipo que só dá para abrir como uma foto.")
    at = 26
    for _block in range(2):
        at += 4 + struct.unpack_from(">I", data, at)[0]
    total, size = struct.unpack_from(">II", data, at)
    if not total or not size:
        return (wide, high), []
    at += 8
    amount = abs(struct.unpack_from(">h", data, at)[0])
    at += 2
    records = []
    for _layer in range(amount):
        top, left, bottom, right, count = struct.unpack_from(">iiiiH", data, at)
        at += 18
        channels = [struct.unpack_from(">hI", data, at + 6 * index) for index in range(count)]
        at += 6 * count
        opacity, _clip, flags, extra = data[at + 8], data[at + 9], data[at + 10], struct.unpack_from(">I", data, at + 12)[0]
        at += 16
        end = at + extra
        length = struct.unpack_from(">I", data, at)[0]
        mask = struct.unpack_from(">iiiiBB", data, at + 4) if length >= 18 else None
        at += 4 + length
        at += 4 + struct.unpack_from(">I", data, at)[0]
        name = data[at + 1:at + 1 + data[at]].decode("latin-1")
        at += (data[at] + 4) // 4 * 4
        folder = 0
        while at + 12 <= end:
            key, length = data[at + 4:at + 8], struct.unpack_from(">I", data, at + 8)[0]
            if key == b"luni":
                letters = struct.unpack_from(">I", data, at + 12)[0]
                name = data[at + 16:at + 16 + letters * 2].decode("utf-16-be", "replace").rstrip("\0")
            elif key == b"lsct":
                folder = struct.unpack_from(">I", data, at + 12)[0]
            at += 12 + length + length % 2
        at = end
        records.append((name, (left, top, right, bottom), channels, opacity, not flags & 2, mask, folder))
    found = []
    for name, (left, top, right, bottom), channels, opacity, shown, mask, folder in records:
        planes, across, down = {}, right - left, bottom - top
        for channel, size in channels:
            box = (across, down) if channel != -2 else (mask[3] - mask[1], mask[2] - mask[0]) if mask else (0, 0)
            if channel in (-2, -1, 0, 1, 2) and min(box) > 0 and box[0] * box[1] <= 200_000_000:
                planes[channel] = _plane(data[at:at + size], *box)
            at += size
        picture = None
        if folder == 0 and all(channel in planes for channel in (0, 1, 2)):
            clear = planes.get(-1) or Image.new("L", (across, down), 255)
            if -2 in planes and not mask[5] & 2:
                from PIL import ImageChops
                shade = Image.new("L", (across, down), mask[4])
                shade.paste(planes[-2], (mask[1] - left, mask[0] - top))
                clear = ImageChops.multiply(clear, shade)
            if opacity < 255:
                clear = clear.point(lambda value: value * opacity // 255)
            picture = Image.merge("RGBA", (planes[0], planes[1], planes[2], clear))
        found.append((name, left, top, shown, folder, picture))
    # As pastas vêm de cima para baixo: uma pasta escondida esconde tudo o que tem dentro.
    hidden, result = [], []
    for name, left, top, shown, folder, picture in reversed(found):
        if folder in (1, 2):
            hidden.append(not shown)
        elif folder == 3:
            hidden and hidden.pop()
        elif picture is not None and shown and not any(hidden):
            result.append(Layer(name, picture, left, top))
    return (wide, high), result[::-1]
