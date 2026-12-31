"""Optional, explicit Wikimedia Commons video search and bounded local download.

No account, API key, browser, import-time network activity or default query.
Only original CC0/public-domain files reported by Commons are returned. WebM
and Ogg/Theora stay in their source container; the editor's FFmpeg importer
must validate/decode them and produce the final MP4.
"""

from __future__ import annotations

from dataclasses import dataclass
import contextlib
import hashlib
from html import unescape
import http.client
import json
from pathlib import Path
import re
import shutil
import ssl
import tempfile
import time
from typing import Callable
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlsplit

from reels_links import LinkReferenceError, _checked_https, _read_chunk, _request_public


MAX_BYTES = 160 * 1024 * 1024
MAX_API_BYTES = 3 * 1024 * 1024
SEARCH_TIMEOUT = 40.0
DOWNLOAD_TIMEOUT = 150.0
MAX_REDIRECTS = 4
MAX_RESULTS = 12
API_HOST = "commons.wikimedia.org"
MEDIA_HOST = "upload.wikimedia.org"
USER_AGENT = "ReelsStudio/1.0 (desktop editor; explicit Wikimedia Commons media search)"
EXTENSIONS = {".mp4": "video/mp4", ".webm": "video/webm", ".ogv": "video/ogg", ".ogg": "video/ogg"}
QUALITY_MINIMUMS = {"any": 0, "1080p": 1, "4k": 2}
_NETWORK_ERRORS = (OSError, http.client.HTTPException, ssl.SSLError, LinkReferenceError)


class StockError(RuntimeError):
    """A short error safe to show in the editor without remote response bodies."""


@dataclass(frozen=True)
class StockClip:
    title: str
    url: str
    width: int
    height: int
    source_page: str
    license: str
    mime: str = ""
    extension: str = ""
    size: int = 0
    license_url: str = ""
    author: str = ""


def resolution_tier(width: int, height: int) -> int:
    """Classify original pixel dimensions in either orientation."""
    short, long = sorted((width, height))
    if short >= 2160 and long >= 3840:
        return 2
    return int(short >= 1080 and long >= 1920)


def _text(value, maximum=240) -> str:
    if not isinstance(value, str):
        return ""
    value = unescape(re.sub(r"<[^>]*>", " ", value))
    value = "".join(c for c in value if ord(c) >= 32 and ord(c) != 127)
    return " ".join(value.split())[:maximum]


def _metadata_value(metadata: dict, name: str) -> str:
    item = metadata.get(name)
    return _text(item.get("value"), 600) if isinstance(item, dict) else ""


def _license(metadata: dict) -> tuple[str, str] | None:
    short = _metadata_value(metadata, "LicenseShortName").casefold()
    code = _metadata_value(metadata, "License").casefold()
    usage = _metadata_value(metadata, "UsageTerms").casefold()
    link = _metadata_value(metadata, "LicenseUrl")
    attribution = _metadata_value(metadata, "AttributionRequired").casefold()
    # Do not widen the requested scope to CC BY / BY-SA or another license.
    if attribution in {"true", "yes", "1"} or any("cc by" in x or "cc-by" in x for x in (short, code, usage)):
        return None
    # License URLs are metadata, never requested. Older Commons entries use
    # HTTP; recognize those identifiers, then expose the canonical HTTPS URL.
    try:
        parsed = urlsplit(link) if link else None
        recognized_host = (parsed and parsed.scheme in {"http", "https"}
                           and parsed.hostname in {"creativecommons.org", "www.creativecommons.org"}
                           and parsed.username is None and parsed.password is None
                           and parsed.port in {None, 80, 443})
    except ValueError:
        recognized_host = False
    license_path = parsed.path.rstrip("/") if recognized_host else ""
    if (short in {"cc0", "cc0 1.0", "cc0 1.0 universal"} or code in {"cc-zero", "cc0"}
            or license_path == "/publicdomain/zero/1.0"):
        return "CC0 1.0", "https://creativecommons.org/publicdomain/zero/1.0/"
    if (short in {"public domain", "public domain mark", "public domain mark 1.0"} or code == "pd"
            or license_path == "/publicdomain/mark/1.0"):
        if _metadata_value(metadata, "Copyrighted").casefold() in {"true", "yes", "1"}:
            return None
        return "Public domain", "https://creativecommons.org/publicdomain/mark/1.0/"
    return None


def _original_url(url: str):
    try:
        parsed = _checked_https(url)
    except LinkReferenceError:
        raise StockError("O vídeo precisa ser um arquivo original HTTPS do Wikimedia Commons.") from None
    # Originals use /wikipedia/commons/<hash1>/<hash2>/<filename>.
    # Thumbnail/transcoded paths and other Wikimedia projects are excluded.
    path = unquote(parsed.path)
    if (parsed.hostname != MEDIA_HOST or parsed.query
            or not re.fullmatch(r"/wikipedia/commons/[0-9a-f]/[0-9a-f]{2}/[^/\\]+", path)
            or Path(path).suffix.casefold() not in EXTENSIONS):
        raise StockError("O vídeo precisa ser um arquivo original do Wikimedia Commons.")
    return parsed


def _length(response, maximum: int) -> int:
    raw = response.getheader("Content-Length")
    try:
        length = int(raw) if raw else 0
    except (TypeError, ValueError):
        raise StockError("O servidor respondeu com um tamanho de arquivo inválido.") from None
    if length < 0 or length > maximum:
        raise StockError("O arquivo excede o limite permitido para esta operação.")
    if (response.getheader("Content-Encoding") or "identity").casefold() not in {"", "identity"}:
        raise StockError("O servidor não forneceu uma resposta direta compatível.")
    return length


def _api(params: dict, deadline: float) -> dict:
    url = "https://commons.wikimedia.org/w/api.php?" + urlencode(params)
    parsed = _checked_https(url)
    connection, response = _request_public(parsed, deadline, headers={
        "User-Agent": USER_AGENT, "Accept": "application/json", "Accept-Encoding": "identity",
    })
    try:
        # No redirects to login, mirrors, external hosts or another API.
        if response.status != 200:
            raise StockError("A busca no Wikimedia Commons está indisponível. Tente novamente mais tarde.")
        declared = _length(response, MAX_API_BYTES)
        content_type = (response.getheader("Content-Type") or "").split(";", 1)[0].strip().casefold()
        if content_type and content_type not in {"application/json", "text/json"}:
            raise StockError("O Wikimedia Commons não retornou uma resposta de busca compatível.")
        chunks, total = [], 0
        while True:
            chunk = _read_chunk(connection, response, deadline)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_API_BYTES:
                raise StockError("A resposta da busca ficou grande demais. Use termos mais específicos.")
            chunks.append(chunk)
        if declared and total != declared:
            raise StockError("A resposta da busca chegou incompleta. Tente novamente.")
        try:
            result = json.loads(b"".join(chunks))
        except (ValueError, UnicodeError):
            raise StockError("Não consegui ler a resposta da busca no Wikimedia Commons.") from None
        if not isinstance(result, dict) or result.get("error"):
            raise StockError("O Wikimedia Commons não concluiu a busca. Tente novamente mais tarde.")
        return result
    finally:
        response.close()
        connection.close()


def _clips(data: dict) -> list[StockClip]:
    query = data.get("query", {})
    pages = query.get("pages", []) if isinstance(query, dict) else []
    if not isinstance(pages, list):
        return []
    result = []
    indexed = list(enumerate(pages[:50]))
    indexed.sort(key=lambda pair: pair[1].get("index", pair[0])
                 if isinstance(pair[1], dict) and type(pair[1].get("index", pair[0])) is int else pair[0])
    for _, page in indexed:
        if not isinstance(page, dict) or page.get("ns") != 6 or not isinstance(page.get("title"), str):
            continue
        info = page.get("imageinfo")
        if not isinstance(info, list) or not info or not isinstance(info[0], dict):
            continue
        info = info[0]
        metadata = info.get("extmetadata")
        if not isinstance(metadata, dict):
            continue
        license_info = _license(metadata)
        if license_info is None:
            continue
        try:
            original = _checked_https(info.get("url", ""))
            tracking = {"utm_source", "utm_campaign", "utm_content"}
            if all(key in tracking for key, _ in parse_qsl(original.query, keep_blank_values=True,
                                                          max_num_fields=12)):
                original = original._replace(query="")
            parsed = _original_url(original.geturl())
            width, height, size = info.get("width"), info.get("height"), info.get("size")
            if (type(width) is not int or type(height) is not int or type(size) is not int
                    or not 1 <= width <= 16384 or not 1 <= height <= 16384 or not 128 <= size <= MAX_BYTES):
                continue
            suffix = Path(unquote(parsed.path)).suffix.casefold()
            mime = info.get("mime", "")
            if mime != EXTENSIONS[suffix] and not (suffix in {".ogv", ".ogg"} and mime == "application/ogg"):
                continue
        except (StockError, LinkReferenceError, ValueError):
            continue
        # Construct the canonical description page ourselves, rather than trust
        # arbitrary metadata URLs or HTML links returned by an uploader.
        title = page["title"]
        source = "https://commons.wikimedia.org/w/index.php?" + urlencode({"title": title})
        result.append(StockClip(_text(title.removeprefix("File:")), parsed.geturl(), width, height,
                                source, license_info[0], mime, suffix, size, license_info[1],
                                _metadata_value(metadata, "Artist")[:240]))
    return result


def search_clips(query: str, *, min_quality: str = "any") -> list[StockClip]:
    """Explicit topic search; return at most 12 original CC0/public-domain videos.

    Empty input returns [] without a request. Dimensions describe the original;
    they do not determine the editor's output aspect ratio. A result is a license
    metadata match, not a guarantee that the scene depicts the intended subject.
    """
    if not isinstance(query, str) or len(query) > 240 or any(ord(c) < 32 or ord(c) == 127 for c in query):
        raise StockError("Use uma busca curta de até 240 caracteres.")
    if not isinstance(min_quality, str) or min_quality not in QUALITY_MINIMUMS:
        raise StockError("Escolha Full HD, 4K ou qualquer qualidade para a busca.")
    minimum = QUALITY_MINIMUMS[min_quality]
    topic = query.strip()
    if not topic:
        return []
    deadline = time.monotonic() + SEARCH_TIMEOUT
    params = {"action": "query", "format": "json", "formatversion": "2", "generator": "search",
              "gsrsearch": "filetype:video " + topic, "gsrnamespace": "6", "gsrlimit": "50",
              "gsrsort": "relevance", "prop": "imageinfo", "iiprop": "url|size|mime|extmetadata",
              "iiextmetadatafilter": "License|LicenseShortName|LicenseUrl|UsageTerms|Copyrighted|AttributionRequired|Artist",
              "iiextmetadatalanguage": "en", "maxlag": "5"}
    found = {}
    try:
        for _ in range(2):
            data = _api(params, deadline)
            for clip in _clips(data):
                if resolution_tier(clip.width, clip.height) >= minimum:
                    found.setdefault(clip.url, clip)
            if len(found) >= MAX_RESULTS:
                break
            continuation = data.get("continue")
            offset = continuation.get("gsroffset") if isinstance(continuation, dict) else None
            if type(offset) is not int or not 0 < offset <= 5000:
                break
            params["gsroffset"] = str(offset)
    except _NETWORK_ERRORS:
        raise StockError("Não consegui consultar o Wikimedia Commons. Confira a conexão e tente novamente.") from None
    # Prefer higher-resolution originals, keeping relevance within each group.
    return sorted(found.values(), key=lambda item: (-resolution_tier(item.width, item.height),
                                                    item.extension != ".mp4"))[:MAX_RESULTS]


def _destination(clip: StockClip, dst: Path) -> Path:
    destination = Path(dst).expanduser()
    if str(destination).startswith("\\\\"):
        raise StockError("Escolha uma pasta local para o vídeo de apoio.")
    suffix = Path(unquote(_original_url(clip.url).path)).suffix.casefold()
    if destination.is_dir() or not destination.suffix:
        stem = re.sub(r"[^\w-]+", "_", Path(clip.title).stem, flags=re.UNICODE).strip("_.")[:60] or "video"
        stem = "commons_" + stem + "_" + hashlib.sha256(clip.url.encode()).hexdigest()[:10]
        destination = destination / (stem + suffix)
    else:
        destination = destination.with_suffix(suffix)
    for component in destination.parts:
        if component == destination.anchor:
            continue
        if component in {".", ".."}:
            continue
        stem = component.split(".", 1)[0].upper()
        if (component.endswith((" ", ".")) or re.search(r'[<>:"|?*\x00-\x1f]', component)
                or stem in {"CON", "PRN", "AUX", "NUL"}
                or re.fullmatch(r"(?:COM|LPT)[1-9]", stem)):
            raise StockError("Escolha um nome de arquivo e pasta válidos para o Windows.")
    if destination.exists() or destination.is_symlink():
        raise StockError("Já existe um arquivo com esse nome. Escolha outro destino.")
    # Reject Windows junctions/reparse points in every existing parent too.
    for parent in (destination.parent, *destination.parent.parents):
        try:
            details = parent.lstat()
        except FileNotFoundError:
            continue
        if parent.is_symlink() or getattr(details, "st_file_attributes", 0) & 0x400:
            raise StockError("Escolha uma pasta local sem atalhos ou redirecionamentos.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    return destination.absolute()


def _container_matches(path: Path, suffix: str) -> bool:
    with path.open("rb") as stream:
        header = stream.read(65536)
    if suffix == ".mp4":
        return len(header) >= 12 and header[4:8] == b"ftyp"
    if suffix == ".webm":
        return header.startswith(b"\x1a\x45\xdf\xa3") and b"webm" in header[:4096]
    return header.startswith(b"OggS") and b"\x80theora" in header


def download_clip(clip: StockClip, dst: Path, report: Callable[[str], None] | None = None) -> Path:
    """Save one original, retaining .mp4/.webm/.ogv/.ogg; never overwrite a file.

    dst may be a directory or filename. A filename gets the actual container's
    extension, so always use the returned Path. The caller must FFprobe/FFmpeg
    validate the local video before importing it. No conversion happens here.
    """
    if not isinstance(clip, StockClip) or clip.license not in {"CC0", "CC0 1.0", "Public domain"}:
        raise StockError("Escolha um resultado CC0 ou de domínio público da busca.")
    if type(clip.size) is not int or not 0 <= clip.size <= MAX_BYTES:
        raise StockError("O vídeo excede o limite de 160 MB ou tem tamanho inválido.")
    parsed = _original_url(clip.url)
    try:
        destination = _destination(clip, dst)
    except OSError:
        raise StockError("Não consegui preparar a pasta local. Confira o destino e a permissão de gravação.") from None
    emit = report or (lambda _: None)
    deadline = time.monotonic() + DOWNLOAD_TIMEOUT
    try:
        emit("Baixando vídeo de apoio do Wikimedia Commons…")
        with tempfile.TemporaryDirectory(prefix="commons_download_", dir=destination.parent) as temporary:
            partial = Path(temporary) / ("original" + destination.suffix)
            for redirect in range(MAX_REDIRECTS + 1):
                _original_url(parsed.geturl())
                connection, response = _request_public(parsed, deadline, headers={"User-Agent": USER_AGENT})
                try:
                    if response.status in {301, 302, 303, 307, 308}:
                        location = response.getheader("Location")
                        if not location or redirect == MAX_REDIRECTS:
                            raise StockError("O vídeo retornou redirecionamentos demais.")
                        parsed = _original_url(urljoin(parsed.geturl(), location))
                        if Path(unquote(parsed.path)).suffix.casefold() != destination.suffix:
                            raise StockError("O servidor mudou o formato do vídeo durante o download.")
                        continue
                    if response.status != 200:
                        raise StockError("Este vídeo do Wikimedia Commons não está disponível agora.")
                    declared = _length(response, MAX_BYTES)
                    mime = (response.getheader("Content-Type") or "").split(";", 1)[0].strip().casefold()
                    allowed = {EXTENSIONS[destination.suffix], "application/octet-stream", "binary/octet-stream", ""}
                    if destination.suffix in {".ogv", ".ogg"}:
                        allowed.add("application/ogg")
                    if mime not in allowed:
                        raise StockError("O servidor não retornou o arquivo de vídeo esperado.")
                    total, last_progress = 0, 0
                    with partial.open("xb") as output:
                        while True:
                            chunk = _read_chunk(connection, response, deadline)
                            if not chunk:
                                break
                            total += len(chunk)
                            if total > MAX_BYTES:
                                raise StockError("O vídeo excede o limite de 160 MB.")
                            output.write(chunk)
                            if total - last_progress >= 8 * 1024 * 1024:
                                emit(f"Vídeo de apoio: {total // (1024 * 1024)} MB recebidos…")
                                last_progress = total
                    if total < 128 or declared and total != declared or clip.size and total != clip.size:
                        raise StockError("O vídeo chegou incompleto ou mudou desde a busca. Busque novamente.")
                    if not _container_matches(partial, destination.suffix):
                        raise StockError("O arquivo recebido não corresponde ao vídeo esperado.")
                    # Exclusive creation prevents replacing an existing original,
                    # even when another task creates the filename during download.
                    created = False
                    try:
                        with destination.open("xb") as output, partial.open("rb") as source:
                            created = True
                            shutil.copyfileobj(source, output, length=65536)
                    except BaseException:
                        if created:
                            with contextlib.suppress(OSError):
                                destination.unlink()
                        raise
                    emit("Vídeo de apoio recebido. Preparando a validação local…")
                    return destination
                finally:
                    response.close()
                    connection.close()
            raise StockError("Não consegui concluir o download do vídeo de apoio.")
    except _NETWORK_ERRORS:
        raise StockError("Não consegui baixar o vídeo de apoio. Confira a conexão e o destino local.") from None
