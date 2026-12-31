"""Local photo decoding shared by the preview and the Reels editor."""

from io import BytesIO
from pathlib import Path


FORMATS = {
    ".jpg": "JPEG", ".jpeg": "JPEG", ".jpe": "JPEG", ".jfif": "JPEG",
    ".png": "PNG", ".webp": "WEBP", ".bmp": "BMP", ".dib": "DIB",
    ".gif": "GIF", ".tif": "TIFF", ".tiff": "TIFF", ".avif": "AVIF",
    ".heic": "HEIF", ".heif": "HEIF", ".hif": "HEIF",
}
PHOTO_SUFFIXES = frozenset(FORMATS)
MAX_PIXELS = 85_000_000


def read_photo(source: Path, *, max_edge: int = 4096):
    """Load one oriented RGB frame and convert an embedded color profile to sRGB."""
    source = Path(source)
    format_name = FORMATS.get(source.suffix.casefold())
    if format_name is None:
        raise ValueError("Escolha uma foto JPG, PNG, WebP, HEIC, AVIF, BMP, TIFF ou GIF.")
    try:
        from PIL import Image, ImageCms, ImageOps
        if format_name == "HEIF":
            from pillow_heif import register_heif_opener
            register_heif_opener(thumbnails=False, depth_images=False, aux_images=False)
    except ImportError as exc:
        raise ValueError("O leitor de fotos está indisponível na instalação do Reels Studio.") from exc

    try:
        with Image.open(source, formats=[format_name]) as original:
            if original.width * original.height > MAX_PIXELS:
                raise ValueError(f"A foto {source.name} ultrapassa 85 megapixels.")
            # Pillow opens the first frame of animated images and the primary HEIF image.
            image = ImageOps.exif_transpose(original)
            image.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
            alpha = (image.convert("RGBA").getchannel("A")
                     if "A" in image.getbands() or "transparency" in image.info else None)
            if image.mode.startswith("I;16"):
                image = image.convert("I").point(lambda value: value / 257).convert("L")
            profile = image.info.get("icc_profile")
            if profile:
                try:
                    native = image if image.mode in {"RGB", "CMYK", "L", "LAB"} else image.convert("RGB")
                    image = ImageCms.profileToProfile(native, ImageCms.getOpenProfile(BytesIO(profile)),
                                                      ImageCms.createProfile("sRGB"), outputMode="RGB")
                except (ImageCms.PyCMSError, OSError, SyntaxError, ValueError):
                    pass
            image = image.convert("RGB")
            if alpha is not None:
                matte = Image.new("RGB", image.size, "#101621")
                matte.paste(image, mask=alpha)
                image = matte
            image.info.clear()
            return image
    except Image.DecompressionBombError as exc:
        raise ValueError(f"A foto {source.name} ultrapassa 85 megapixels.") from exc
    except (OSError, SyntaxError, OverflowError) as exc:
        raise ValueError(f"Não consegui abrir a foto {source.name}. Confira o arquivo ou salve outra cópia.") from exc


def normalize_photo(source: Path, destination: Path) -> Path:
    with read_photo(source) as image:
        image.save(destination, format="PNG", compress_level=2)
    return destination
