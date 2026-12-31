"""Baixa fotos públicas por link para usar na edição, sem login.

Instagram: página de incorporação do próprio post, com todas as fotos dele.
Pinterest: dados públicos do Pin, no tamanho original (de Pin de vídeo, a capa).
CapCut: a capa do próprio modelo. Outros sites: link direto da imagem ou a capa
da página. TikTok e X não entregam a foto sem login.
"""

from __future__ import annotations

from hashlib import sha256
import http.client
from io import BytesIO
from html import unescape
import json
import os
from pathlib import Path
import re
import tempfile
import time
from urllib.parse import urljoin, urlsplit

from reels_links import (INSTAGRAM_HOSTS, MAX_REDIRECTS, TIKTOK_HOSTS, LinkReferenceError, _checked_https, _is_pinterest,
                         _other_service, _read_chunk, _request_public, _resolve_shared, _with_https, checked_link)

FOLDER = "Fotos"
MAX_PHOTO = 40 * 1024 * 1024
MAX_PAGE = 6 * 1024 * 1024
MAX_PHOTOS = 20
SUFFIXES = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp", "GIF": ".gif", "AVIF": ".avif"}
IMAGE_HOSTS = (".cdninstagram.com", ".fbcdn.net", ".pinimg.com")
CAPCUT_HOSTS = (".capcut.com", ".capcutshare.com")
CAPCUT_IMAGES = (".ibyteimg.com", ".capcutcdn.com", ".capcut.com")
PRINT = "Salve a imagem ou tire um print e use Copiar de uma foto."
CAPCUT_GONE = ("Esse link do CapCut não mostra o modelo (pode ter sido apagado ou estar bloqueado). "
               "No CapCut, tire um print do modelo e use Copiar de uma foto.")
CAPCUT_LIST = ("Esse link do CapCut é de uma lista de modelos. Abra um modelo só, toque em Compartilhar, "
               "copie o link e tente de novo.")
IS_VIDEO = "Esse link é de vídeo. Para copiar o estilo dele, cole em “2. Referência e estilo”."


class PhotoLinkError(RuntimeError):
    """Mensagem pronta para a tela; nunca inclui o link."""


def address_from(text: str) -> str:
    """O único endereço dentro do texto copiado."""
    text = text.strip() if isinstance(text, str) and len(text) <= 8192 else ""
    found = list(dict.fromkeys(item.rstrip(".,;!)]}") for item in re.findall(r"https?://[^\s<>\"]+", text, re.I)))
    if not found and text and not re.search(r"\s", text):
        fixed = _with_https(text)
        found = [fixed] if fixed.startswith("https://") else []
    if not found:  # endereço sem https no meio de uma frase
        found = [_with_https(item.rstrip(".,;!)]}")) for item in re.findall(
            r"(?<![\w./@-])(?:(?:www|br|m)\.)?(?:capcut\.com|pinterest\.com|pin\.it|instagram\.com)/[^\s<>\"]+", text, re.I)]
    if len(found) > 1:  # veio junto outro endereço (loja de aplicativos, perfil): fica o do modelo
        known = [item for item in found if re.match(
            r"https?://(?:[a-z]+\.)?(?:capcut\.com|capcutshare\.com|pinterest\.[a-z.]+|pin\.it|instagram\.com)/", item, re.I)]
        found = known if len(known) == 1 else found
    if len(found) != 1:
        raise PhotoLinkError("Copie só o link da foto (CapCut, Instagram ou Pinterest) e tente de novo.")
    return re.sub(r"^http://", "https://", found[0], flags=re.I)


def _get(address: str, limit: int, *, accept: str, hosts=None, seconds: float = 40, ended: list | None = None) -> bytes:
    """GET público, com DNS conferido e redirecionamentos revalidados."""
    deadline = time.monotonic() + seconds
    parsed = _checked_https(address)
    for _ in range(MAX_REDIRECTS + 1):
        if hosts and not parsed.hostname.endswith(hosts):
            raise PhotoLinkError("O site mandou a foto de um endereço inesperado.")
        connection, response = _request_public(parsed, deadline, headers={
            "User-Agent": "Mozilla/5.0", "Accept": accept, "Accept-Language": "pt-BR,pt;q=0.9"})
        try:
            if response.status in (301, 302, 303, 307, 308):
                parsed = _checked_https(urljoin(parsed.geturl(), response.getheader("Location") or ""))
                continue
            if response.status != 200:
                raise PhotoLinkError("Essa foto não está disponível publicamente.")
            data = bytearray()
            while chunk := _read_chunk(connection, response, deadline):
                data += chunk
                if len(data) > limit:
                    raise PhotoLinkError("Essa foto é grande demais.")
            if ended is not None:
                ended.append(parsed.geturl())
            return bytes(data)
        finally:
            response.close()
            connection.close()
    raise PhotoLinkError("O link tem redirecionamentos demais.")


def _largest(srcset: str) -> str | None:
    options = [(int(width), link) for link, width in re.findall(r"(\S+)\s+(\d+)w", srcset)]
    return max(options, key=lambda option: option[0])[1] if options else None


def _instagram(address: str) -> tuple[str, list[str]]:
    code = urlsplit(_resolve_shared(checked_link(address))).path.split("/")[2]
    page = _get(f"https://www.instagram.com/p/{code}/embed/captioned/", MAX_PAGE, accept="text/html").decode("utf-8", "replace")
    context = re.search(r'"contextJSON":("(?:[^"\\]|\\.)*")', page)
    if context:
        try:
            media = json.loads(json.loads(context[1]))["gql_data"]["shortcode_media"]
            nodes = [edge["node"] for edge in (media.get("edge_sidecar_to_children") or {}).get("edges", [])] or [media]
            photos = [node["display_url"] for node in nodes if not node.get("is_video")]
        except (KeyError, TypeError, ValueError):
            photos, nodes = [], []
        if photos:
            return f"Instagram {code}", photos
        if nodes:
            raise PhotoLinkError(IS_VIDEO)
    picture = re.search(r'<img[^>]*class="EmbeddedMediaImage"[^>]*>', page)
    if picture is None or re.search(r'data-media-type="GraphVideo"', page):
        raise PhotoLinkError(IS_VIDEO if picture or "GraphVideo" in page else
                             "Não consegui abrir essa foto do Instagram. O perfil pode ser privado ou o post foi apagado.")
    tag = unescape(picture[0])
    source = re.search(r'srcset="([^"]+)"', tag)
    link = _largest(source[1]) if source else None
    plain = re.search(r'\ssrc="([^"]+)"', tag)
    if not link and not plain:
        raise PhotoLinkError("Não consegui abrir essa foto do Instagram.")
    return f"Instagram {code}", [link or plain[1]]


def _capcut(address: str) -> str:
    """Endereço da capa, no tamanho inteiro, do modelo do próprio link.

    A página também traz as capas de modelos recomendados (``coverUrl``): essas não servem.
    """
    ended: list[str] = []
    try:
        page = _get(address, MAX_PAGE, accept="text/html", ended=ended).decode("utf-8", "replace")
    except PhotoLinkError:
        raise PhotoLinkError(CAPCUT_GONE) from None
    for block in re.findall(r"<script[^>]*ld\+json[^>]*>(.*?)</script>", page, re.S):
        try:
            data = json.loads(block)
            if data.get("@type") == "VideoObject":
                cover = data["thumbnailUrl"]
                cover = cover[0] if isinstance(cover, list) else cover
                if isinstance(cover, str) and cover.startswith("https://"):
                    return cover
        except (AttributeError, KeyError, IndexError, TypeError, ValueError):
            continue
    path = urlsplit(ended[0]).path
    if "/template-detail/" in path and "default-tool" not in path:
        for tag in re.findall(r"<meta[^>]+>", page[:600_000]):
            if "og:image" in tag and (found := re.search(r'content="(https://[^"]+-image\.image[^"]*)"', tag)):
                return unescape(found[1])
    if re.search(r"/(?:explore|template|templates|resource|creator)(?:/|$)", path):
        raise PhotoLinkError(CAPCUT_LIST)
    raise PhotoLinkError(CAPCUT_GONE)


def _pinterest(root: Path, address: str, report=lambda message: None) -> tuple[str, list[str]]:
    from reels_discover import _ask

    final = _resolve_shared(checked_link(address))
    text = _ask(root, ["--skip-download", "--no-playlist", "--ignore-no-formats-error", "--print",
                       "%(.{id,duration,thumbnails})j", "--", final], 40, "Pinterest")
    try:
        data = json.loads(text.splitlines()[0])
        pictures = [item for item in data["thumbnails"] if item.get("url")]
    except (IndexError, KeyError, TypeError, ValueError):
        raise PhotoLinkError(f"Não consegui abrir esse Pin. Ele pode ser privado ou ter sido apagado. {PRINT}") from None
    if data.get("duration"):
        report("Esse Pin é de vídeo: usando a capa…")
    pictures.sort(key=lambda item: ("/originals/" in item["url"], (item.get("width") or 0) * (item.get("height") or 0)))
    if not pictures:
        raise PhotoLinkError(f"Esse Pin não tem imagem para baixar. {PRINT}")
    return f"Pinterest {data['id']}", [pictures[-1]["url"]]


def _cover(data: bytes, address: str) -> str | None:
    """Imagem principal de uma página (loja, blog), ou None quando não é página."""
    if b"<html" not in data[:4000].lower() and b"<!doctype" not in data[:200].lower():
        return None
    page = data.decode("utf-8", "replace")
    found = None
    for tag in re.findall(r"<meta[^>]+>", page[:600_000]):
        if re.search(r"""(?:property|name)=["'](?:og|twitter):image["']""", tag):
            found = found or re.search(r"""content=["']([^"']+)["']""", tag)
    return urljoin(address, unescape(found[1])) if found else None


def _save(folder: Path, name: str, data: bytes) -> Path:
    from PIL import Image
    from reels_photos import read_photo

    try:
        with Image.open(BytesIO(data)) as image:
            suffix = SUFFIXES[image.format]
    except (KeyError, OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        raise PhotoLinkError("Esse link não leva direto a uma foto. Abra a foto, copie o endereço da imagem "
                             "ou salve no computador e use Adicionar arquivos.") from None
    target = folder / f"{name}{suffix}"
    descriptor, partial = tempfile.mkstemp(prefix=".foto_", suffix=suffix, dir=folder)
    try:
        with os.fdopen(descriptor, "wb") as output:
            output.write(data)
        read_photo(Path(partial), max_edge=64).close()  # abre de verdade antes de entregar
        os.replace(partial, target)
    except ValueError as error:
        raise PhotoLinkError(str(error).replace(Path(partial).name, "baixada")) from None
    finally:
        Path(partial).unlink(missing_ok=True)
    return target


def fetch(root: Path, text: str, report=lambda message: None) -> list[Path]:
    """Baixa a foto (ou todas as fotos do post) e devolve os arquivos em ``Fotos``."""
    root = Path(root)
    try:
        address = address_from(text)
        host = _checked_https(address).hostname
        report("Procurando a foto…")
        hosts = IMAGE_HOSTS
        if host in INSTAGRAM_HOSTS:
            name, links = _instagram(address)
        elif _is_pinterest(host):
            name, links = _pinterest(root, address, report)
        elif host in TIKTOK_HOSTS or _other_service(host):
            raise PhotoLinkError(f"O {_other_service(host) or 'TikTok'} não libera a foto por link. "
                                 "Salve a foto no computador e use Adicionar arquivos.")
        else:
            name, links, hosts = f"Foto {sha256(address.encode()).hexdigest()[:12]}", [address], None
            if f".{host}".endswith(CAPCUT_HOSTS):
                name, links, hosts = name.replace("Foto", "CapCut"), [_capcut(address)], CAPCUT_IMAGES
        folder = root / FOLDER
        folder.mkdir(exist_ok=True)
        saved, links = [], links[:MAX_PHOTOS]
        for index, link in enumerate(links, 1):
            report("Baixando a foto…" if len(links) == 1 else f"Baixando foto {index} de {len(links)}…")
            data = _get(link, MAX_PHOTO, accept="image/jpeg,image/png,image/webp;q=0.9,*/*;q=0.5", hosts=hosts)
            if hosts is None and (cover := _cover(data, link)):  # é uma página: vale a imagem de capa dela
                data = _get(cover, MAX_PHOTO, accept="image/jpeg,image/png,image/webp;q=0.9,*/*;q=0.5")
            saved.append(_save(folder, name if len(links) == 1 else f"{name} {index:02d}", data))
        return saved
    except PhotoLinkError:
        raise
    except LinkReferenceError as error:
        message = str(error)
        if "Pinterest" in message:
            raise PhotoLinkError("Cole o link de um Pin só, não de uma pasta, busca ou perfil. Abra o Pin, toque em "
                                 "Compartilhar e copie o link." if "Cole o link" in message else
                                 f"Não consegui abrir esse link curto do Pinterest. Abra o Pin e copie o endereço completo. {PRINT}") from None
        raise PhotoLinkError("Cole o link de um post, não de um perfil ou página." if "Cole o link" in message else
                             message.replace("do vídeo", "da foto").replace("O vídeo", "A foto")) from None
    except (OSError, http.client.HTTPException):
        raise PhotoLinkError("Não consegui baixar a foto. Confira a internet e tente de novo.") from None
