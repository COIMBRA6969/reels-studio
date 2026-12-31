"""Referencias publicas HTTPS, temporarias e validadas antes da analise local.

Instagram e TikTok usam yt-dlp, com SnapSave como alternativa para Reels publicos.
Links diretos usam TLS com DNS publico fixado por conexao e redirects manuais.
"""

from __future__ import annotations

from contextlib import contextmanager
import contextlib
import ctypes
from hashlib import sha256
from html.parser import HTMLParser
import http.client
import ipaddress
import json
import math
import os
from pathlib import Path
from queue import Empty, Queue
import re
import shutil
import socket
import ssl
import stat
from string import ascii_lowercase, digits
import subprocess
import tempfile
from threading import Thread
import time
from typing import Callable, Iterator
from urllib.parse import parse_qs, quote, unquote, urlencode, urljoin, urlsplit, urlunsplit


MAX_BYTES = 160 * 1024 * 1024
MAX_DURATION = 30 * 60.0
DIRECT_TIMEOUT = 150.0
DOWNLOADER_TIMEOUT = 150.0
PROBE_TIMEOUT = 20.0
MAX_REDIRECTS = 5
RETRY_PAUSES = (0, 3, 8)
INSTAGRAM_HOSTS = frozenset({"instagram.com", "www.instagram.com", "m.instagram.com"})
TIKTOK_HOSTS = frozenset({"tiktok.com", "www.tiktok.com", "vm.tiktok.com", "vt.tiktok.com"})
YOUTUBE_HOSTS = frozenset({"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be"})
FACEBOOK_HOSTS = frozenset({"facebook.com", "www.facebook.com", "m.facebook.com", "web.facebook.com", "fb.watch"})
TWITTER_HOSTS = frozenset({"x.com", "www.x.com", "twitter.com", "www.twitter.com", "mobile.twitter.com"})
# yt-dlp extractors allowed for each additional service.
OTHER_SERVICES = {"YouTube": "youtube", "Facebook": "facebook,facebook:reel", "Pinterest": "Pinterest", "X": "twitter"}
SNAPSAVE_ORIGIN = "https://snapsave.app"
SNAPSAVE_CDN = "d.rapidcdn.app"
SNAPSAVE_REPLY_LIMIT = 1024 * 1024
INSTAGRAM_FAILURE = (
    "Não consegui baixar este Reel público. O Instagram pode exigir login ou o vídeo estar indisponível. "
    "Abra o link no navegador ou use um vídeo que você já tenha salvo."
)
TIKTOK_FAILURE = (
    "Não consegui baixar este vídeo público do TikTok sem login. "
    "Ele pode estar indisponível, restrito ou exigir verificação. Use um vídeo que você já tenha salvo."
)


class LinkReferenceError(RuntimeError):
    """Safe to show in the GUI: never includes the supplied URL or query tokens."""


class PermanentLinkError(LinkReferenceError):
    """Trying again would give the same answer."""


def _public_ip(value: str) -> bool:
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address):
        embedded = [address.ipv4_mapped, address.sixtofour]
        if address.teredo:
            embedded.extend(address.teredo)
        if address in ipaddress.ip_network("64:ff9b::/96"):
            embedded.append(ipaddress.IPv4Address(int(address) & 0xFFFFFFFF))
        if any(item is not None and not _public_ip(str(item)) for item in embedded):
            return False
    return (address.is_global and not address.is_multicast and not address.is_reserved
            and not address.is_unspecified and not address.is_loopback and not address.is_link_local)


def _checked_https(link: str):
    if not isinstance(link, str) or len(link) > 8192:
        raise LinkReferenceError("Cole um link HTTPS público de Instagram, TikTok ou de um vídeo MP4/MOV.")
    value = link.strip()
    if not value or any(ord(c) < 32 or ord(c) == 127 for c in value) or "\\" in value:
        raise LinkReferenceError("O link informado não é um endereço HTTPS válido.")
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or "").rstrip(".").encode("idna").decode("ascii").lower()
        port = parsed.port
        invalid = (parsed.scheme.lower() != "https" or not host or parsed.username is not None
                   or parsed.password is not None or port not in (None, 443) or "%" in host)
    except (ValueError, UnicodeError):
        raise LinkReferenceError("O link informado não é um endereço HTTPS válido.") from None
    if invalid:
        raise LinkReferenceError("Use um link HTTPS público, sem usuário, senha ou porta personalizada.")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if ("." not in host or host.endswith((".localhost", ".local", ".internal", ".lan"))
                or host in {"localhost", "localhost.localdomain"}):
            raise LinkReferenceError("Endereços locais ou internos não são aceitos como referência.")
    else:
        if not _public_ip(host):
            raise LinkReferenceError("Endereços locais ou internos não são aceitos como referência.")
    netloc = f"[{host}]" if ":" in host else host
    path = quote(parsed.path or "/", safe="/%:@!$&'()*+,;=-._~")
    query = quote(parsed.query, safe="=&%+:,;@/?$!'()*-._~")
    return urlsplit(urlunsplit(("https", netloc, path, query, "")))


def _with_https(link: str) -> str:
    """People type or copy these addresses without https://."""
    match = re.match(r"(?:http://)?((?:(?:[a-z]+\.)?(?:instagram|tiktok|youtube|facebook|pinterest|twitter)\.com|"
                     r"(?:www\.)?x\.com|youtu\.be|fb\.watch|pin\.it|(?:[a-z]+\.)?pinterest\.(?:pt|es|com\.br|co\.uk)|"
                     r"(?:www\.)?capcut\.com|mobile\.capcutshare\.com)/.*)", link.strip(), re.I) \
        if isinstance(link, str) else None
    return "https://" + match.group(1) if match else link


def _tiktok_link(parsed) -> tuple[str, str]:
    """Only one post or an official short link; strip tracking query strings."""
    host = parsed.hostname
    if host in {"tiktok.com", "www.tiktok.com"}:
        post = re.fullmatch(r"/@([A-Za-z0-9._-]{1,128})/video/([0-9]{1,32})/?", parsed.path)
        if post:
            return "video", f"https://www.tiktok.com/@{post.group(1)}/video/{post.group(2)}"
        short = re.fullmatch(r"/t/([A-Za-z0-9_-]{1,128})/?", parsed.path)
        if short:
            return "short", f"https://www.tiktok.com/t/{short.group(1)}/"
    elif host in {"vm.tiktok.com", "vt.tiktok.com"}:
        short = re.fullmatch(r"/([A-Za-z0-9_-]{1,128})/?", parsed.path)
        if short:
            return "short", f"https://{host}/{short.group(1)}/"
    raise LinkReferenceError("Cole o link de um vídeo público individual do TikTok ou seu link curto oficial.")


def _is_pinterest(host: str) -> bool:
    return host == "pin.it" or bool(re.fullmatch(r"(?:[a-z]{2,3}\.)?pinterest\.(?:com|pt|es|com\.br|co\.uk)", host))


def _other_service(host: str) -> str | None:
    if host in YOUTUBE_HOSTS:
        return "YouTube"
    if host in FACEBOOK_HOSTS:
        return "Facebook"
    if host in TWITTER_HOSTS:
        return "X"
    return "Pinterest" if _is_pinterest(host) else None


def _other_link(parsed, service: str) -> str:
    """One individual video, rebuilt from its identifier so nothing else is forwarded."""
    host, path, query = parsed.hostname, parsed.path, parse_qs(parsed.query, max_num_fields=64)
    if service == "YouTube":
        found = (re.fullmatch(r"/([A-Za-z0-9_-]{11})/?", path) if host == "youtu.be"
                 else re.fullmatch(r"/(?:shorts|embed|live)/([A-Za-z0-9_-]{11})/?", path))
        code = found.group(1) if found else (query.get("v") or [""])[0] if path == "/watch" and host != "youtu.be" else ""
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", code):
            return f"https://www.youtube.com/watch?v={code}"
    elif service == "Facebook":
        if host == "fb.watch":
            found = re.fullmatch(r"/([A-Za-z0-9_-]{3,64})/?", path)
            if found:
                return f"https://fb.watch/{found.group(1)}/"
        else:
            shared = re.fullmatch(r"/share/([rv])/([A-Za-z0-9_-]{3,64})/?", path)
            if shared:
                return f"https://www.facebook.com/share/{shared.group(1)}/{shared.group(2)}/"
            found = re.fullmatch(r"/(?:reel|[A-Za-z0-9._-]{1,128}/videos(?:/[^/]{1,200})?)/([0-9]{5,32})/?", path)
            code = found.group(1) if found else (query.get("v") or [""])[0] if path in {"/watch", "/watch/"} else ""
            if re.fullmatch(r"[0-9]{5,32}", code):
                return f"https://www.facebook.com/reel/{code}/"
    elif service == "X":
        found = re.fullmatch(r"/([A-Za-z0-9_]{1,32})/status/([0-9]{5,25})(?:/video/[0-9])?/?", path)
        if found:
            return f"https://x.com/{found.group(1)}/status/{found.group(2)}"
    elif host == "pin.it":
        found = re.fullmatch(r"/([A-Za-z0-9]{3,32})/?", path)
        if found:
            return f"https://pin.it/{found.group(1)}"
    else:
        found = re.fullmatch(r"/pin/(?:[^/]{1,200}--)?([0-9]{5,32})(?:/.*)?", path)
        if found:
            return f"https://www.pinterest.com/pin/{found.group(1)}/"
    raise LinkReferenceError(f"Cole o link de um vídeo público individual do {service}, não de um perfil ou página.")


def checked_link(link: str) -> str:
    """Syntactic validation for UI use; DNS is checked again during download."""
    parsed = _checked_https(_with_https(link))
    if parsed.hostname in INSTAGRAM_HOSTS:
        shared = re.fullmatch(r"/share/((?:reel/|p/)?[A-Za-z0-9_-]{3,128})/?", parsed.path)
        if shared:
            return f"https://www.instagram.com/share/{shared.group(1)}/"
        # The same video is reachable as /reel/, /reels/, /p/, /tv/ or below its author's name.
        found = re.fullmatch(r"/(?:[A-Za-z0-9._]{1,64}/)?(?:reels?|p|tv)/([A-Za-z0-9_-]{3,128})/?", parsed.path)
        if not found or found.group(1) == "audio":
            raise LinkReferenceError("Cole o link de um Reel público individual do Instagram.")
        return f"https://www.instagram.com/reel/{found.group(1)}/"
    if parsed.hostname in TIKTOK_HOSTS:
        return _tiktok_link(parsed)[1]
    service = _other_service(parsed.hostname)
    if service:
        return _other_link(parsed, service)
    suffix = Path(unquote(parsed.path)).suffix.casefold()
    if suffix not in {".mp4", ".mov"}:
        raise LinkReferenceError("Use um link de vídeo do Instagram, TikTok, YouTube, Facebook, Pinterest ou X, "
                                 "ou um link direto para MP4/MOV.")
    return parsed.geturl()


def link_from_paste(text: str) -> str:
    """Find one supported link in a URL, a share message or a Markdown link."""
    text = text.strip() if isinstance(text, str) else ""
    if len(text) > 8192:
        raise LinkReferenceError("Copie apenas o link público do vídeo de referência.")
    if not any(character.isspace() for character in text):
        try:
            return checked_link(text)
        except LinkReferenceError:
            pass
    found = set()
    for match in re.finditer(r"(?:https?://|(?<![\w./-])(?:www\.|vm\.|vt\.|m\.)?(?:instagram|tiktok|youtube|facebook|pinterest|twitter|x)"
                             r"\.com/|(?<![\w./-])(?:youtu\.be|fb\.watch|pin\.it)/)[^\s<>\"()\[\]]+",
                             text, flags=re.I):
        try:
            found.add(checked_link(match.group().replace(r"\&", "&").rstrip(".,;!]}")))
        except LinkReferenceError:
            continue
    if len(found) != 1:
        raise LinkReferenceError("Cole um único link de vídeo do Instagram, TikTok, YouTube, Facebook, Pinterest ou X.")
    return found.pop()


def _remaining(deadline: float) -> float:
    left = deadline - time.monotonic()
    if left <= 0:
        raise LinkReferenceError("O download demorou demais. Tente novamente ou use um vídeo salvo.")
    return left


def _resolve_public(host: str, deadline: float):
    results = Queue(maxsize=1)

    def resolve():
        try:
            results.put(socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM))
        except Exception:
            results.put(None)

    Thread(target=resolve, daemon=True).start()
    try:
        addresses = results.get(timeout=min(8.0, _remaining(deadline)))
    except Empty:
        raise LinkReferenceError("Não consegui localizar o servidor público do vídeo.") from None
    if not addresses:
        raise LinkReferenceError("Não consegui localizar o servidor público do vídeo.")
    answer, seen = [], set()
    for family, kind, protocol, _, address in addresses:
        if family not in (socket.AF_INET, socket.AF_INET6) or not _public_ip(address[0]):
            raise LinkReferenceError("O endereço do vídeo aponta para uma rede local ou interna e foi recusado.")
        key = (family, address)
        if key not in seen:
            seen.add(key)
            answer.append((family, kind, protocol, address))
    return answer[:8]


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, address, timeout):
        super().__init__(host, port=443, timeout=timeout, context=ssl.create_default_context())
        self.public_address = address

    def connect(self):
        family, kind, protocol, address = self.public_address
        raw = socket.socket(family, kind, protocol)
        try:
            raw.settimeout(self.timeout)
            raw.connect(address)  # No second DNS lookup; blocks DNS rebinding.
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


def _request_public(parsed, deadline, *, body=None, headers=None):
    request_headers = {
        "User-Agent": "ReelsStudio/1.0 (public video reference)",
        "Accept": "video/mp4,video/quicktime,application/octet-stream;q=0.8",
        "Accept-Encoding": "identity",
    }
    request_headers.update(headers or {})
    for address in _resolve_public(parsed.hostname, deadline):
        connection = _PinnedHTTPSConnection(parsed.hostname, address, min(12, _remaining(deadline)))
        try:
            target = parsed.path + ("?" + parsed.query if parsed.query else "")
            connection.request("POST" if body is not None else "GET", target,
                               body=body, headers=request_headers)
            return connection, connection.getresponse()
        except (OSError, http.client.HTTPException):
            connection.close()
    raise LinkReferenceError("Não consegui conectar ao servidor público do vídeo.")


def _read_chunk(connection, response, deadline, size=65536):
    left = _remaining(deadline)
    transport = connection.sock
    if transport is None:
        transport = getattr(getattr(response.fp, "raw", None), "_sock", None)
    if transport is not None:
        transport.settimeout(min(10.0, left))
    return response.read1(size)


def _resolve_tiktok(link: str, deadline: float) -> str:
    """Follow HTTP redirects only, inside the exact official host allowlist."""
    parsed = _checked_https(link)
    visited = set()
    for redirect in range(MAX_REDIRECTS + 1):
        kind, normalized = _tiktok_link(parsed)
        parsed = _checked_https(normalized)
        if kind == "video":
            _resolve_public(parsed.hostname, deadline)
            return normalized
        if normalized in visited:
            raise LinkReferenceError(TIKTOK_FAILURE)
        visited.add(normalized)
        connection, response = _request_public(parsed, deadline)
        try:
            if response.status not in (301, 302, 303, 307, 308) or redirect == MAX_REDIRECTS:
                raise LinkReferenceError(TIKTOK_FAILURE)
            location = response.getheader("Location")
            if not location:
                raise LinkReferenceError(TIKTOK_FAILURE)
            target = _checked_https(urljoin(parsed.geturl(), location))
            if target.hostname not in TIKTOK_HOSTS:
                raise LinkReferenceError(TIKTOK_FAILURE)
            # Validate the next path before making any request to it. Login,
            # profiles, live pages, home pages and external hosts never qualify.
            _tiktok_link(target)
            parsed = target
        finally:
            response.close()
            connection.close()
    raise LinkReferenceError(TIKTOK_FAILURE)


def _resolve_instagram(link: str) -> str:
    """Turn an Instagram share link into its Reel address, without cookies or login."""
    deadline = time.monotonic() + 20.0
    for _ in range(MAX_REDIRECTS):
        parsed = _checked_https(link)
        if parsed.hostname not in INSTAGRAM_HOSTS:
            break
        if not parsed.path.startswith("/share/"):
            return checked_link(link)
        connection, response = _request_public(parsed, deadline)
        try:
            target = response.getheader("Location") if response.status in {301, 302, 303, 307, 308} else None
        finally:
            response.close()
            connection.close()
        if not target:
            break
        link = urljoin(link, target)
    raise LinkReferenceError("Não consegui abrir esse link de compartilhamento. "
                             "No Instagram, abra o Reel, toque em Copiar link e cole de novo.")


def _resolve_other(link: str) -> str:
    """Follow a Facebook or Pinterest short link, only within that same service."""
    service, deadline = _other_service(urlsplit(link).hostname), time.monotonic() + 20.0
    for _ in range(MAX_REDIRECTS):
        parsed = _checked_https(link)
        if _other_service(parsed.hostname) != service and not (service == "Pinterest" and parsed.hostname == "api.pinterest.com"):
            break
        with contextlib.suppress(LinkReferenceError):
            final = _other_link(parsed, service)
            if not _short_other(final):
                return final
        connection, response = _request_public(parsed, deadline)
        try:
            target = response.getheader("Location") if response.status in {301, 302, 303, 307, 308} else None
        finally:
            response.close()
            connection.close()
        if not target:
            break
        link = urljoin(link, target)
    raise LinkReferenceError(f"Não consegui abrir esse link curto do {service}. Abra o vídeo e copie o endereço completo.")


def _short_other(link: str) -> bool:
    return link.startswith(("https://fb.watch/", "https://www.facebook.com/share/", "https://pin.it/"))


def _download_direct(link: str, folder: Path, report, *, expected_host=None) -> Path:
    parsed = _checked_https(link)
    deadline = time.monotonic() + DIRECT_TIMEOUT
    for redirect in range(MAX_REDIRECTS + 1):
        if expected_host and parsed.hostname != expected_host:
            raise LinkReferenceError("O servidor redirecionou o download para um endereço inesperado.")
        connection, response = _request_public(parsed, deadline)
        try:
            if response.status in (301, 302, 303, 307, 308):
                location = response.getheader("Location")
                if not location or redirect == MAX_REDIRECTS:
                    raise LinkReferenceError("O link tem redirecionamentos demais ou não leva a um vídeo.")
                parsed = _checked_https(urljoin(parsed.geturl(), location))
                continue
            if response.status != 200:
                raise LinkReferenceError("O vídeo não está disponível publicamente neste link. Use um vídeo salvo.")
            content_type = (response.getheader("Content-Type") or "").split(";", 1)[0].strip().lower()
            if content_type and content_type not in {
                    "video/mp4", "video/quicktime", "application/octet-stream", "binary/octet-stream"}:
                raise LinkReferenceError("O link não aponta diretamente para um vídeo MP4/MOV.")
            if (response.getheader("Content-Encoding") or "identity").lower() not in ("", "identity"):
                raise LinkReferenceError("O servidor não forneceu um arquivo de vídeo direto compatível.")
            try:
                declared = int(response.getheader("Content-Length") or "0")
            except ValueError:
                declared = 0
            if declared > MAX_BYTES:
                raise PermanentLinkError("A referência excede o limite de 160 MB. Use um vídeo menor.")
            suffix = ".mov" if Path(unquote(parsed.path)).suffix.casefold() == ".mov" else ".mp4"
            destination = folder / ("reference" + suffix)
            total, last_report = 0, 0
            with destination.open("xb") as output:
                while True:
                    chunk = _read_chunk(connection, response, deadline)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_BYTES:
                        raise PermanentLinkError("A referência excede o limite de 160 MB. Use um vídeo menor.")
                    output.write(chunk)
                    if total - last_report >= 8 * 1024 * 1024:
                        report(f"Baixando referência... {total // (1024 * 1024)} MB")
                        last_report = total
            if total < 128 or (declared > 0 and total != declared):
                raise LinkReferenceError("O download do vídeo ficou incompleto. Tente novamente ou use um vídeo salvo.")
            return destination
        finally:
            response.close()
            connection.close()
    raise LinkReferenceError("Não consegui obter um arquivo de vídeo neste link.")


def _reparse(path: Path) -> bool:
    info = path.lstat()
    return path.is_symlink() or bool(getattr(info, "st_file_attributes", 0)
                                    & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _files(folder: Path) -> list[Path]:
    answer, pending, seen = [], [folder], 0
    while pending:
        parent = pending.pop()
        for path in parent.iterdir():
            seen += 1
            if seen > 64 or _reparse(path):
                raise LinkReferenceError("O download gerou arquivos inesperados e foi cancelado.")
            if path.is_dir():
                pending.append(path)
            elif path.is_file():
                answer.append(path)
            elif os.path.lexists(path):  # otherwise it was renamed while being listed
                raise LinkReferenceError("O download gerou um arquivo incompativel.")
    return answer


class _KillJob:
    def __init__(self, process):
        self.handle = None
        if os.name != "nt":
            return
        try:
            from ctypes import wintypes

            class Basic(ctypes.Structure):
                _fields_ = [("ProcessTime", ctypes.c_longlong), ("JobTime", ctypes.c_longlong),
                            ("Flags", wintypes.DWORD), ("MinWorking", ctypes.c_size_t),
                            ("MaxWorking", ctypes.c_size_t), ("Active", wintypes.DWORD),
                            ("Affinity", ctypes.c_size_t), ("Priority", wintypes.DWORD),
                            ("Scheduling", wintypes.DWORD)]

            class IO(ctypes.Structure):
                _fields_ = [(name, ctypes.c_ulonglong) for name in
                            ("Read", "Write", "Other", "ReadBytes", "WriteBytes", "OtherBytes")]

            class Extended(ctypes.Structure):
                _fields_ = [("Basic", Basic), ("IO", IO), ("ProcessMemory", ctypes.c_size_t),
                            ("JobMemory", ctypes.c_size_t), ("PeakProcess", ctypes.c_size_t),
                            ("PeakJob", ctypes.c_size_t)]

            self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            self.kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
            self.kernel.CreateJobObjectW.restype = wintypes.HANDLE
            self.kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                                           ctypes.c_void_p, wintypes.DWORD]
            self.kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
            self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            handle = self.kernel.CreateJobObjectW(None, None)
            if not handle:
                return
            limits = Extended()
            limits.Basic.Flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if (not self.kernel.SetInformationJobObject(handle, 9, ctypes.byref(limits), ctypes.sizeof(limits))
                    or not self.kernel.AssignProcessToJobObject(handle, int(process._handle))):
                self.kernel.CloseHandle(handle)
                return
            self.handle = handle
        except Exception:
            self.close()

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


def _start(command, cwd: Path, *, capture=False):
    options = {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    environment = os.environ.copy()
    runtime = cwd.parent / "runtime"
    runtime.mkdir(exist_ok=True)
    environment.update(TEMP=str(runtime), TMP=str(runtime), PYTHONIOENCODING="utf-8")
    process = subprocess.Popen([str(arg) for arg in command], cwd=cwd, env=environment,
                               stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, **options)
    return process, _KillJob(process)


def _finish(process, job):
    if process.poll() is None:
        if os.name == "nt":
            with contextlib.suppress(Exception):
                subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=5,
                               creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            import signal
            with contextlib.suppress(OSError):
                os.killpg(process.pid, signal.SIGKILL)
        with contextlib.suppress(OSError):
            process.kill()
    job.close()
    with contextlib.suppress(Exception):
        process.wait(timeout=5)
    if process.stdout is not None:
        process.stdout.close()


def _social_command(executable: Path, link: str, folder: Path, service: str) -> list[str]:
    template = str(folder).replace("%", "%%") + f"/{service.lower()}.%(ext)s"
    # Instagram serves 1080p only as separate HTTPS video and audio files, which
    # yt-dlp joins without re-encoding. Below 1080p, keep one progressive file:
    # prefer a muxed MP4, but allow intentionally silent posts.
    formats = ("bestvideo[ext=mp4][protocol=https][width>=1080]+bestaudio[ext=m4a][protocol=https]/"
               "best[ext=mp4][protocol=https]/best[ext=mov][protocol=https]")
    joining = ["--merge-output-format", "mp4",
               "--ffmpeg-location", str(executable.parent.parent.parent / "ffmpeg")]
    if service == "TikTok":
        joining = []
        formats = ("best*[ext=mp4][protocol=https][vcodec!=none][vcodec!=bytevc2][acodec!=none]/"
                   "best*[ext=mp4][protocol=https][vcodec!=none][vcodec!=bytevc2]/"
                   "best*[ext=mov][protocol=https][vcodec!=none][vcodec!=bytevc2][acodec!=none]/"
                   "best*[ext=mov][protocol=https][vcodec!=none][vcodec!=bytevc2]")
    elif service in OTHER_SERVICES:
        size = "[width<=1920][height<=1920]"
        formats = (f"bv*[ext=mp4][vcodec^=avc1][protocol=https]{size}+ba[ext=m4a][protocol=https]/"
                   f"b[ext=mp4][protocol=https]{size}/bv*[ext=mp4][protocol=https]{size}+ba[ext=m4a][protocol=https]/"
                   "b[ext=mp4][protocol=https]/bv[ext=mp4][protocol=https]")
    return [str(executable), "--ignore-config", "--no-config-locations", "--no-plugin-dirs",
            "--no-js-runtimes", "--no-remote-components", "--no-exec",
            "--no-playlist", "--playlist-items", "1", "--no-cookies", "--no-cookies-from-browser",
            "--no-cache-dir", "--no-geo-bypass", "--proxy", "", "--quiet", "--no-warnings",
            "--no-progress", "--no-write-info-json", "--no-write-thumbnail", "--no-write-subs",
            "--no-write-auto-subs", "--no-mtime", "--socket-timeout", "15", "--retries", "1",
            "--fragment-retries", "1", "--extractor-retries", "1", "--concurrent-fragments", "1",
            "--max-filesize", str(MAX_BYTES), "--fixup", "never", "--use-extractors", OTHER_SERVICES.get(service, service),
            "--format", formats, *joining,
            "--paths", str(folder), "--output", template, "--", link]


def _instagram_command(executable: Path, link: str, folder: Path) -> list[str]:
    return _social_command(executable, link, folder, "Instagram")


def _tiktok_command(executable: Path, link: str, folder: Path) -> list[str]:
    return _social_command(executable, link, folder, "TikTok")


def _download_social(root: Path, link: str, folder: Path, report, *, service: str) -> Path:
    executable = root / "Ferramentas" / "plugins" / "roteiro" / "yt-dlp.exe"
    if not executable.is_file():
        raise PermanentLinkError(f"O recurso de links do {service} não está instalado. Use um vídeo salvo.")
    deadline = time.monotonic() + DOWNLOADER_TIMEOUT
    if service == "TikTok":
        report("Conferindo o link público do TikTok...")
        link = _resolve_tiktok(link, deadline)
        command = _tiktok_command(executable, link, folder)
        failure = TIKTOK_FAILURE
        report("Tentando baixar o vídeo público do TikTok, sem login...")
    elif service in OTHER_SERVICES:
        _resolve_public(urlsplit(link).hostname, deadline)
        command = _social_command(executable, link, folder, service)
        failure = (f"Não consegui baixar este vídeo do {service} sem login. Ele pode ser privado, restrito "
                   "ou grande demais. Use um vídeo que você já tenha salvo.")
        report(f"Baixando o vídeo público do {service}, sem login...")
    else:
        _resolve_public("www.instagram.com", deadline)
        command = _instagram_command(executable, link, folder)
        failure = INSTAGRAM_FAILURE
        report("Tentando baixar o Reel público, sem login...")
    _remaining(deadline)
    process, job = _start(command, folder)
    try:
        while process.poll() is None:
            _remaining(deadline)
            try:
                sizes = [path.stat().st_size for path in _files(folder)]
            except FileNotFoundError:
                continue  # yt-dlp renames and removes its parts while joining video and audio
            # While joining, the parts and the finished file briefly exist together.
            if sum(sizes) > 2 * MAX_BYTES or max(sizes, default=0) > MAX_BYTES:
                raise PermanentLinkError("A referência excede o limite de 160 MB. Use um vídeo menor.")
            time.sleep(0.1)
        if process.returncode:
            raise LinkReferenceError(failure)
    finally:
        _finish(process, job)
    files = _files(folder)
    if sum(path.stat().st_size for path in files) > MAX_BYTES:
        raise PermanentLinkError("A referência excede o limite de 160 MB. Use um vídeo menor.")
    videos = [path for path in files if path.suffix.casefold() in {".mp4", ".mov"}]
    if len(videos) != 1 or len(files) != 1:
        raise LinkReferenceError(failure)
    return videos[0]


class _SnapSaveDownloads(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        href = dict(attrs).get("href")
        if not href or not href.startswith(f"https://{SNAPSAVE_CDN}/"):
            return
        parsed = _checked_https(href)
        query = parse_qs(parsed.query, max_num_fields=32)
        if parsed.path == "/v2" and query.get("token") and "1" in query.get("dl", []):
            self.links.append(parsed.geturl())


def _snapsave_media_url(reply: bytes) -> str:
    # The form sends an encoded HTML fragment. Read only the data arguments,
    # then parse the download anchor without running the returned JavaScript.
    source = reply.decode("utf-8")
    _, _, arguments = source.partition("decodeURIComponent(escape(r))}(")
    packed, _, alphabet, offset, radix, _ = json.loads(f"[{arguments.partition('))')[0]}]")
    if not (isinstance(packed, str) and isinstance(alphabet, str) and alphabet.isascii()
            and len(set(alphabet)) == len(alphabet) and type(radix) is int and type(offset) is int
            and 2 <= radix <= 36 and radix < len(alphabet) and 0 <= offset <= 65535):
        raise ValueError("Invalid SnapSave payload")
    separator = alphabet[radix]
    groups = packed.removesuffix(separator).split(separator)
    symbols = alphabet[:radix]
    translation = str.maketrans(symbols, (digits + ascii_lowercase)[:radix])
    if any(not 1 <= len(group) <= 16 or any(c not in symbols for c in group) for group in groups):
        raise ValueError("Invalid SnapSave digits")
    decoded = bytes(int(group.translate(translation), radix) - offset for group in groups).decode("utf-8")
    _, _, assignment = decoded.partition('getElementById("download-section").innerHTML = ')
    fragment, _ = json.JSONDecoder().raw_decode(assignment.lstrip())
    if not isinstance(fragment, str):
        raise ValueError("Invalid SnapSave HTML")
    parser = _SnapSaveDownloads()
    parser.feed(fragment)
    parser.close()
    if len(set(parser.links)) != 1:
        raise ValueError("No unique SnapSave video")
    return parser.links[0]


def _download_snapsave(link: str, folder: Path, report) -> Path:
    report("Tentando baixar o Reel público pelo SnapSave, sem login...")
    endpoint = _checked_https(f"{SNAPSAVE_ORIGIN}/action.php?lang=en")
    deadline = time.monotonic() + 25.0
    connection, response = _request_public(endpoint, deadline,
        body=urlencode({"url": checked_link(link)}).encode("ascii"), headers={
            "Accept": "text/html,application/javascript;q=0.9",
            "Content-Type": "application/x-www-form-urlencoded",
            "Origin": SNAPSAVE_ORIGIN,
            "Referer": SNAPSAVE_ORIGIN + "/",
        })
    try:
        if response.status != 200 or response.getheader("cf-mitigated") == "challenge":
            raise LinkReferenceError(INSTAGRAM_FAILURE)
        payload = bytearray()
        while chunk := _read_chunk(connection, response, deadline):
            payload.extend(chunk)
            if len(payload) > SNAPSAVE_REPLY_LIMIT:
                raise LinkReferenceError(INSTAGRAM_FAILURE)
        video = _snapsave_media_url(payload)
    finally:
        response.close()
        connection.close()
    return _download_direct(video, folder, report, expected_host=SNAPSAVE_CDN)


def _download_instagram(root: Path, link: str, folder: Path, report) -> Path:
    # Both services refuse valid public Reels now and then; a later attempt usually succeeds.
    for attempt, pause in enumerate(RETRY_PAUSES, start=1):
        if pause:
            report(f"O Instagram não respondeu. Tentando de novo ({attempt} de {len(RETRY_PAUSES)})...")
            time.sleep(pause)
        try:
            return _try_instagram(root, link, folder, report)
        except PermanentLinkError:
            raise
        except LinkReferenceError:
            continue
    raise LinkReferenceError(INSTAGRAM_FAILURE)


def _try_instagram(root: Path, link: str, folder: Path, report) -> Path:
    # Separate yt-dlp's partial files from the alternative provider's download.
    with tempfile.TemporaryDirectory(prefix="instagram_", dir=folder.parent) as direct:
        try:
            path = _download_social(root, link, Path(direct), report, service="Instagram")
        except PermanentLinkError:
            raise
        except LinkReferenceError:
            pass
        else:
            return path.rename(folder / path.name)
    try:
        return _download_snapsave(link, folder, report)
    except PermanentLinkError:
        raise
    except (LinkReferenceError, OSError, http.client.HTTPException, ValueError, TypeError):
        raise LinkReferenceError(INSTAGRAM_FAILURE) from None


def _download_tiktok(root: Path, link: str, folder: Path, report, service="TikTok") -> Path:
    for attempt, pause in enumerate(RETRY_PAUSES, start=1):
        if pause:
            report(f"O {service} não respondeu. Tentando de novo ({attempt} de {len(RETRY_PAUSES)})...")
            time.sleep(pause)
        with tempfile.TemporaryDirectory(prefix="social_", dir=folder.parent) as direct:
            try:
                path = _download_social(root, link, Path(direct), report, service=service)
            except PermanentLinkError:
                raise
            except LinkReferenceError as error:
                failure = error
            else:
                return path.rename(folder / path.name)
    raise failure


def _probe_local(root: Path, path: Path, *, working_directory: Path | None = None):
    executable = root / "Ferramentas" / "ffmpeg" / ("ffprobe.exe" if os.name == "nt" else "ffprobe")
    if not executable.is_file():
        raise LinkReferenceError("A instalação do editor está incompleta: não encontrei o verificador de vídeo.")
    if _reparse(path) or not 128 <= path.stat().st_size <= MAX_BYTES:
        raise LinkReferenceError("O download não gerou um arquivo de vídeo compatível.")
    command = [executable, "-v", "error", "-protocol_whitelist", "file", "-f", "mov",
               "-enable_drefs", "0", "-probesize", "10000000", "-analyzeduration", "5000000",
               "-show_entries", "format=format_name,duration:stream=codec_type,codec_name,codec_tag_string,width,height,duration:stream_disposition=attached_pic",
               "-of", "json", path]
    process, job = _start(command, working_directory or path.parent, capture=True)
    try:
        output, _ = process.communicate(timeout=PROBE_TIMEOUT)
        if process.returncode:
            raise ValueError("probe")
        info = json.loads(output)
        formats = set(info.get("format", {}).get("format_name", "").split(","))
        video = next(item for item in info.get("streams", [])
                     if item.get("codec_type") == "video"
                     and not item.get("disposition", {}).get("attached_pic"))
        duration = 0.0
        for candidate in (video.get("duration"), info.get("format", {}).get("duration")):
            try:
                candidate = float(candidate)
                if math.isfinite(candidate) and candidate > 0:
                    duration = candidate
                    break
            except (TypeError, ValueError):
                pass
        valid = (bool(formats & {"mov", "mp4"}) and video.get("codec_name") not in (None, "unknown")
                 and video.get("codec_tag_string") not in {"encv", "enca"}
                 and 0 < int(video.get("width", 0)) <= 16384 and 0 < int(video.get("height", 0)) <= 16384
                 and math.isfinite(duration) and 0 < duration <= MAX_DURATION)
        if not valid:
            raise ValueError("video")
    except Exception:
        raise LinkReferenceError("O arquivo recebido não é um MP4/MOV válido de até 30 minutos. Use um vídeo salvo.") from None
    finally:
        _finish(process, job)


def _resolve_shared(checked: str) -> str:
    instagram = checked.startswith("https://www.instagram.com/share/")
    if not instagram and not _short_other(checked):
        return checked
    try:
        return _resolve_instagram(checked) if instagram else _resolve_other(checked)
    except (OSError, http.client.HTTPException, ssl.SSLError):
        raise LinkReferenceError("Não consegui abrir esse link de compartilhamento. Confira a internet.") from None


@contextmanager
def local_reference(root: Path, link: str, report: Callable[[str], None]) -> Iterator[Path]:
    """Keep one validated local reference alive throughout the with body."""
    checked = _resolve_shared(checked_link(link))
    root = Path(root).resolve(strict=True)
    temporary_root = root / "Temp"
    temporary_root.mkdir(exist_ok=True)
    if _reparse(temporary_root) or temporary_root.resolve().parent != root:
        raise LinkReferenceError("A pasta temporária precisa ser uma pasta local normal do editor.")
    temporary = tempfile.TemporaryDirectory(prefix="referencia_link_", dir=temporary_root)
    folder = Path(temporary.name).resolve()
    download = folder / "download"
    download.mkdir()
    try:
        try:
            report("Preparando referência pública...")
            if urlsplit(checked).hostname in INSTAGRAM_HOSTS:
                path = _download_instagram(root, checked, download, report)
            elif urlsplit(checked).hostname in TIKTOK_HOSTS:
                path = _download_tiktok(root, checked, download, report)
            elif service := _other_service(urlsplit(checked).hostname):
                path = _download_tiktok(root, checked, download, report, service)
            else:
                report("Baixando referência pública...")
                path = _download_direct(checked, download, report)
            if path.resolve().parent != download:
                raise LinkReferenceError("O download gerou um caminho incompativel.")
            report("Conferindo o vídeo recebido...")
            _probe_local(root, path)
        except LinkReferenceError:
            raise
        except (OSError, http.client.HTTPException, ssl.SSLError):
            raise LinkReferenceError("Não consegui obter o vídeo público. Tente novamente ou use um vídeo salvo.") from None
        yield path
    finally:
        last_error = None
        for _ in range(12):
            try:
                temporary.cleanup()
                last_error = None
                break
            except OSError as exc:
                last_error = exc
                time.sleep(0.1)
        if last_error is not None:
            raise LinkReferenceError("Não consegui limpar a referência temporária. Feche a prévia e tente novamente.") from None


def prepare_saved_reference(root: Path, link: str, report: Callable[[str], None]) -> Path:
    """Resolve a pasted link independently of rendering and save one verified local copy."""
    canonical = _resolve_shared(checked_link(link))
    root = Path(root).resolve(strict=True)
    folder = root / "Referencias"
    folder.mkdir(exist_ok=True)
    if _reparse(folder) or folder.resolve() != folder:
        raise LinkReferenceError("A pasta Referencias precisa ficar diretamente na pasta do Reels Studio.")
    parsed = urlsplit(canonical)
    if parsed.hostname in INSTAGRAM_HOSTS:
        name = "Reel " + parsed.path.split("/")[2]
    else:
        prefix = "TikTok" if parsed.hostname in TIKTOK_HOSTS else _other_service(parsed.hostname) or "Vídeo"
        name = f"{prefix} {sha256(canonical.encode()).hexdigest()[:16]}"

    def verified_saved(saved: Path) -> Path:
        temp = root / "Temp"
        temp.mkdir(exist_ok=True)
        if _reparse(temp) or temp.resolve() != temp:
            raise LinkReferenceError("A pasta Temp precisa ficar diretamente na pasta do Reels Studio.")
        with tempfile.TemporaryDirectory(prefix="conferir_referencia_", dir=temp) as temporary:
            work = Path(temporary) / "probe"
            work.mkdir()
            _probe_local(root, saved, working_directory=work)
        return saved

    for suffix in (".mp4", ".mov"):
        saved = folder / (name + suffix)
        if saved.exists():
            return verified_saved(saved)

    with local_reference(root, canonical, report) as video:
        saved = folder / (name + video.suffix.casefold())
        stage = None
        try:
            with tempfile.NamedTemporaryFile(prefix=".reels_ref_", suffix=".tmp", dir=folder, delete=False) as out:
                stage = Path(out.name)
                with video.open("rb") as source:
                    shutil.copyfileobj(source, out)
            if stage.stat().st_size != video.stat().st_size:
                raise LinkReferenceError("A cópia da referência ficou incompleta. Tente novamente.")
            try:
                stage.rename(saved)
            except FileExistsError:
                return verified_saved(saved)
        finally:
            if stage is not None:
                stage.unlink(missing_ok=True)
    return saved
